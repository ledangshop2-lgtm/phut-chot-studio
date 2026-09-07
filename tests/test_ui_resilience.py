"""Regression checks for delayed web responses and desktop drag scrolling."""
import threading
import pathlib

from playwright.sync_api import sync_playwright
from app.remote.controller import RemoteController
from app.remote.http_server import RemoteHttpServer
from tests.test_remote_server import FakeRuntime


def test_web_delayed_logs_and_focused_input(tmp_path):
    controller = RemoteController(FakeRuntime(tmp_path))
    created = controller.create_item({"name":"Kiểm tra sơ đồ"})["item"]
    server = RemoteHttpServer(controller, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route('**/api/screenshot*', lambda route: route.fulfill(status=204))
            page.goto(f"http://127.0.0.1:{server.port}")
            page.wait_for_function("() => state !== null")
            # Hold a response, navigate away, then deliver the old response.
            page.evaluate("""() => {
                window.originalApi = api;
                api = path => path.startsWith('/api/events')
                    ? new Promise(resolve => window.finishEvents = resolve) : originalApi(path);
                currentView='logs'; render();
            }""")
            page.evaluate("currentView='items'; render(); finishEvents({events:[]})")
            page.wait_for_timeout(100)
            assert not page.locator('#log-content').count()
            assert not errors
            # Background refresh must preserve an input and its focus.
            page.evaluate("""() => {
                api=originalApi;
                const input=document.createElement('input'); input.id='qa-input';
                content.append(input); input.value='Nội dung chưa lưu'; input.focus();
            }""")
            page.evaluate("loadState(false)")
            assert page.locator('#qa-input').input_value() == 'Nội dung chưa lưu'
            assert page.locator('#qa-input').evaluate('(el)=>el===document.activeElement')
            # The selected log tab survives polling.
            page.evaluate("currentView='logs'; render();")
            page.locator('[data-log-tab="file"]').click()
            page.wait_for_selector('.log-box')
            page.evaluate('loadState(false)')
            page.wait_for_selector('.log-box')
            assert page.locator('[data-log-tab="file"]').get_attribute('class').endswith('on')
            for width in (390, 1440):
                page.set_viewport_size({"width":width,"height":900})
                page.evaluate("currentView='home'; render();")
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for view in ('settings', 'nurture'):
                page.evaluate(f"currentView='{view}'; render();")
                page.wait_for_function("() => !content.textContent.includes('Đang đọc')")
                if view == 'settings':
                    page.wait_for_selector('.settings-group')
                else:
                    page.wait_for_selector('[data-action="nurture-add"]')
            page.evaluate("openGraph(state.items[0].id)")
            page.wait_for_selector('#graph-dialog[open]')
            assert page.locator('#graph-stage').bounding_box()['height'] > 300
            page.locator('#graph-add').click()
            assert page.locator('[data-add-type]').count() > 10
            page.locator('#picker-dialog .sheet-head button').click()
            page.locator('[data-detail]').first.click()
            page.wait_for_selector('#node-dialog[open]')
            page.locator('[data-node-tab="params"]').click()
            text = page.locator('#node-body [data-key="text"]')
            assert text.count() == 1
            # Save while closing must finish before the graph loses its item id.
            page.evaluate("""() => {
                window.savedApi=api;
                api=async (path, options) => {
                    if(path.endsWith('/update')) await new Promise(resolve=>window.finishSave=resolve);
                    return savedApi(path, options);
                };
            }""")
            text.fill('Bản nháp cần lưu trước khi đóng')
            page.locator('#node-dialog .sheet-head button').click()
            page.wait_for_function('() => typeof finishSave === "function"')
            page.locator('#graph-close').click()
            assert page.locator('#graph-dialog').evaluate('(el)=>el.open')
            # Restore API before releasing so a coalesced save is not held again.
            page.evaluate('api=savedApi; finishSave()')
            page.locator('#graph-dialog').wait_for(state='hidden')
            saved = controller.item_detail(created['id'])['item']
            assert saved['blocks'][0]['params']['text'] == 'Bản nháp cần lưu trước khi đóng'
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        controller.shutdown()


def test_drag_scroll_repeats_and_stops_when_hidden():
    from PySide6.QtWidgets import QApplication
    from app.ui.card_grid import CardGrid
    app = QApplication.instance() or QApplication([])
    grid = CardGrid()
    calls = []
    grid._auto_scroll = lambda point: calls.append(point)
    grid.show()
    grid._scroll_timer.start()
    from PySide6.QtTest import QTest
    QTest.qWait(110)
    assert len(calls) >= 2
    grid.hide()
    assert not grid._scroll_timer.isActive()
    grid.close()
    app.processEvents()
