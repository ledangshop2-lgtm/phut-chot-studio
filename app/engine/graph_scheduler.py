"""Small dependency-aware scheduler used by the graph executor.

The scheduler deliberately knows nothing about packets, profiles, browsers, or
the database.  It only guarantees that a node starts after all of its direct
predecessors have completed.  Independent ready nodes run concurrently and a
newly-unblocked node starts immediately; it does not wait for an unrelated
"wave" of nodes to finish.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from typing import TypeVar


NodeT = TypeVar("NodeT", bound=Hashable)
ResultT = TypeVar("ResultT")


async def run_ready_graph(
    nodes: Sequence[NodeT],
    predecessors: Mapping[NodeT, Iterable[NodeT]],
    run_node: Callable[[NodeT, Mapping[NodeT, ResultT]], Awaitable[ResultT]],
    *,
    cancel_event: asyncio.Event | None = None,
) -> dict[NodeT, ResultT]:
    """Run a DAG as soon as each node's predecessor results are available.

    ``nodes`` defines the stable scheduling/error-reporting order.  The mapping
    passed to ``run_node`` is a per-node snapshot in the same order as that
    node's ``predecessors`` iterable, which lets packet routing stay
    deterministic even when sibling nodes finish in a different order.

    On the first node error, external cancellation, or caller cancellation, all
    currently-running sibling tasks are cancelled *and awaited* before this
    coroutine exits.  Awaiting cleanup is important for profile locks and child
    subprocesses owned by node runners.
    """
    ordered = list(nodes)
    if len(set(ordered)) != len(ordered):
        raise ValueError("Graph scheduler received duplicate node IDs")
    if not ordered:
        return {}

    known = set(ordered)
    order_index = {node: index for index, node in enumerate(ordered)}
    parents: dict[NodeT, tuple[NodeT, ...]] = {}
    children: dict[NodeT, list[NodeT]] = defaultdict(list)

    for node in ordered:
        # A source may have several edges/ports into one target.  Readiness is
        # still tied to completion of the source node once, so de-duplicate the
        # predecessor IDs while retaining edge-defined order.
        unique_parents = tuple(dict.fromkeys(predecessors.get(node, ())))
        unknown = [parent for parent in unique_parents if parent not in known]
        if unknown:
            raise ValueError(
                f"Graph node {node!r} refers to unknown predecessor(s): {unknown!r}"
            )
        parents[node] = unique_parents
        for parent in unique_parents:
            children[parent].append(node)

    remaining = {node: len(parents[node]) for node in ordered}
    ready = [node for node in ordered if remaining[node] == 0]
    results: dict[NodeT, ResultT] = {}
    running: dict[asyncio.Task[ResultT], NodeT] = {}
    scheduled: set[NodeT] = set()
    cancel_waiter: asyncio.Task[bool] | None = None
    if cancel_event is not None:
        cancel_waiter = asyncio.create_task(
            cancel_event.wait(), name="graph-cancellation-waiter"
        )

    def schedule_ready() -> None:
        ready.sort(key=order_index.__getitem__)
        while ready:
            node = ready.pop(0)
            if node in scheduled:
                continue
            dependency_results = {
                parent: results[parent] for parent in parents[node]
            }
            task = asyncio.create_task(
                run_node(node, dependency_results), name=f"graph-node:{node}"
            )
            running[task] = node
            scheduled.add(node)

    try:
        while len(results) < len(ordered):
            schedule_ready()
            if not running:
                blocked = [node for node in ordered if node not in results]
                raise ValueError(
                    "Graph contains a cycle or unresolved dependencies: "
                    f"{blocked!r}"
                )

            wait_for: set[asyncio.Task] = set(running)
            if cancel_waiter is not None:
                wait_for.add(cancel_waiter)
            done, _ = await asyncio.wait(
                wait_for, return_when=asyncio.FIRST_COMPLETED
            )

            # Cancellation wins over coincident node completion.  This avoids
            # opening a downstream node after the user has already pressed Stop.
            if cancel_waiter is not None and cancel_waiter in done:
                raise asyncio.CancelledError()

            completed = sorted(
                (task for task in done if task in running),
                key=lambda task: order_index[running[task]],
            )
            batch: list[tuple[NodeT, ResultT]] = []
            failures: list[tuple[NodeT, BaseException]] = []
            for task in completed:
                node = running.pop(task)
                try:
                    batch.append((node, task.result()))
                except BaseException as exc:  # includes task cancellation
                    failures.append((node, exc))

            if failures:
                # Results/exceptions from every task in this completed batch
                # have been consumed; report the first in stable graph order.
                raise failures[0][1]

            # Publish the entire completed batch before unblocking children.
            # A fan-in therefore sees a complete, immutable predecessor snapshot.
            for node, result in batch:
                results[node] = result
            for node, _ in batch:
                for child in children.get(node, ()):
                    remaining[child] -= 1
                    if remaining[child] == 0:
                        ready.append(child)
    finally:
        active = list(running)
        for task in active:
            if not task.done():
                task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        if cancel_waiter is not None:
            if not cancel_waiter.done():
                cancel_waiter.cancel()
            await asyncio.gather(cancel_waiter, return_exceptions=True)

    return results
