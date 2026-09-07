"""Management endpoints shared by the remote controller; no widget instances."""
from __future__ import annotations

import pathlib
import time

from app import nodes
from app.core.models import BlockType
from app.core.config import AppConfig, DEFAULT_VPN_COUNTRIES, PROJECT_ROOT, save_config


class RemoteManagement:
    def mark_done(self, item_id):
        from .controller import RemoteError
        from app.engine.item_completion import mark_item_completed
        with self._lock:
            if item_id in self.rt.running_items():
                raise RemoteError('Mục đang chạy, chưa thể đánh dấu xong.', 409)
            ok, message = mark_item_completed(self._find_item(item_id), self.cfg)
            if not ok:
                raise RemoteError(message)
            self._stage_cache.pop(item_id, None)
        return dict(ok=True, message=message)

    def _stages(self, item):
        with self._lock:
            cached = self._stage_cache.get(item.id)
            signature = item.model_dump_json()
            if cached and cached[0] == signature and time.monotonic() - cached[1] < 8:
                return cached[2]
            events = [e for e in self._events if e.get('item') == item.id]
            revision = self._event_seq
        # Disk reads must not hold the event lock while workers report progress.
        start = next((n for n in range(len(events)-1, -1, -1)
                      if events[n].get('type') == 'item_start'), 0)
        rows = [self._node_summary(item, b, events[start:], include_rows=False)
                for b in item.blocks if b.enabled]
        with self._lock:
            if revision == self._event_seq:
                self._stage_cache[item.id] = (signature, time.monotonic(), rows)
        return rows

    def node_types(self):
        swaps = nodes.swap_choices()
        return [dict(type=s.type, label=s.label, category=s.category.value,
                     params=[list(p) for p in s.params], inputs=list(s.inputs), outputs=list(s.outputs),
                     hint=s.hint, branchable=s.branchable, image_capable=s.image_capable,
                     swap=[v.value for v in swaps.get(BlockType(s.type), [])])
                for s in nodes.all_specs()]

    def browse(self, path=''):
        from .controller import RemoteError
        places = [{'name': 'Dự án', 'path': str(PROJECT_ROOT)},
                  {'name': 'Kết quả', 'path': str(self.cfg.folders.output_root or self.cfg.folders.base)}]
        places += [{'name': f'{letter}:', 'path': f'{letter}:/'} for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
                   if pathlib.Path(f'{letter}:/').is_dir()]
        if not path:
            return dict(ok=True, path='', parent=None, places=places, entries=[])
        folder = pathlib.Path(path).expanduser().resolve()
        if folder.is_file():
            folder = folder.parent
        if not folder.is_dir():
            raise RemoteError('Không tìm thấy thư mục.', 404)
        entries = []
        try:
            for child in folder.iterdir():
                try:
                    stat = child.stat()
                    entries.append(dict(name=child.name, path=str(child), dir=child.is_dir(), size=stat.st_size))
                except OSError:
                    continue
        except OSError as exc:
            raise RemoteError('Không đọc được thư mục.', 403) from exc
        entries.sort(key=lambda e: (not e['dir'], e['name'].casefold()))
        return dict(ok=True, path=str(folder), parent=str(folder.parent) if folder.parent != folder else '',
                    places=places, entries=entries)

    def voices(self):
        from app.core.voice_store import catalog
        return dict(ok=True, voices=catalog(self.cfg))

    def settings(self):
        from app.ui.settings_dialog import SettingsDialog
        groups = []
        raw = self.cfg.model_dump(mode='json')
        def field(path, label, kind, options=None):
            value = raw
            for part in path.split('.'):
                value = value.get(part, 0) if isinstance(value, dict) else None
            return dict(path=path, label=label, kind=kind, options=options, value=value)
        for key, title in [('exec','Thực thi'), ('folders','Thư mục'), ('gpm','Profile'),
                           ('flow','Flow'), ('edit','Dựng video'), ('youtube','YouTube'),
                           ('nurture','Nuôi kênh'), ('ui','Giao diện')]:
            fields = [field(p, label, 'folder' if key == 'folders' else kind, options)
                      for p, label, kind, options in getattr(SettingsDialog, key.upper())]
            if key == 'nurture':
                fields += [field(p, label, 'range') for label, p, _, _ in SettingsDialog.NURTURE_RANGES]
                fields += [field(p, label, 'float') for label, p in SettingsDialog.NURTURE_CHANCES]
            groups.append(dict(key=key, title=title, fields=fields))
        groups.append(dict(key='threads', title='Số luồng', fields=[
            field('concurrency.max_items', 'Số mục đồng thời', 'int'),
            *[field(f'concurrency.node_limits.{s.type}', s.label, 'int') for s in nodes.all_specs()]]))
        fields = []
        for name, value in raw['urban_vpn_rotation'].items():
            kind = 'multi' if name == 'countries' else 'bool' if isinstance(value, bool) else 'int' if isinstance(value, int) else 'float' if isinstance(value, float) else 'text'
            fields.append(field(f'urban_vpn_rotation.{name}', name, kind,
                                list(DEFAULT_VPN_COUNTRIES) if name == 'countries' else None))
        groups.append(dict(key='vpn', title='Đổi IP', fields=fields))
        return dict(ok=True, groups=groups)

    def update_settings(self, payload):
        from .controller import RemoteError
        with self._lock:
            fields = {f['path']: f for g in self.settings()['groups'] for f in g['fields']}
            values = payload.get('values')
            if not isinstance(values, dict) or not values or set(values) - fields.keys():
                raise RemoteError('Danh sách cài đặt rỗng hoặc có trường không hợp lệ.')
            raw = self.cfg.model_dump(mode='json')
            try:
                for path, value in values.items():
                    f = fields[path]
                    if f['kind'] == 'range':
                        if not isinstance(value, (list, tuple)) or len(value) != 2:
                            raise ValueError('Khoảng cần hai giá trị.')
                        value = sorted(float(v) for v in value)
                    if f['kind'] == 'choice' and value not in f['options']:
                        raise ValueError('Lựa chọn không hợp lệ.')
                    if f['kind'] == 'multi' and (not isinstance(value, list) or any(v not in f['options'] for v in value)):
                        raise ValueError('Danh sách lựa chọn không hợp lệ.')
                    dest = raw
                    parts = path.split('.')
                    for part in parts[:-1]:
                        dest = dest.setdefault(part, {})
                    dest[parts[-1]] = value
                updated = AppConfig.model_validate(raw)
            except (ValueError, TypeError) as exc:
                raise RemoteError(f'Cài đặt không hợp lệ: {exc}') from exc
            save_config(updated)
            # Keep the root object used by the runtime and running workers.
            for key in type(updated).model_fields:
                setattr(self.cfg, key, getattr(updated, key))
            self._stage_cache.clear()
            self._disk_cache.clear()
            self.record({'type':'settings_saved'})
        return dict(ok=True)

    def nurture_state(self):
        from app.nurture.languages import country_items, language_of
        profiles = {p.id: p.name for p in self.db.list_profiles()}
        rows = self.db.list_nurture_channels()
        for row in rows:
            row['profile_label'] = profiles.get(row['profile_id'], row['profile_name'])
            row['language_hint'] = language_of(row['country'])
        return dict(ok=True, channels=rows, countries=[dict(code=c, label=l) for c,l in country_items()],
                    running=bool(self.cfg.nurture.enabled), active=sum(bool(r['enabled']) for r in rows),
                    missing='' if any(r['enabled'] for r in rows) else 'Chưa có kênh nào được bật.',
                    log=self.db.list_nurture_log(limit=120))

    def _nurture_channel(self, channel_id):
        from .controller import RemoteError
        row = next((r for r in self.db.list_nurture_channels() if r['id'] == channel_id), None)
        if row is None:
            raise RemoteError('Không tìm thấy kênh.', 404)
        return row

    def nurture_add(self, payload):
        from .controller import RemoteError
        profiles = self.db.list_profiles()
        profile = next((p for p in profiles if p.id == payload.get('profile_id')), None) if payload.get('profile_id') else next(iter(profiles), None)
        if profile is None:
            raise RemoteError('Hãy chọn profile đã đồng bộ.')
        cid = self.db.upsert_nurture_channel(dict(profile_id=profile.id, profile_name=profile.name,
                                                country='VN', enabled=0))
        self.record({'type':'nurture_channel_added', 'channel':cid})
        return dict(ok=True, id=cid)

    def nurture_update(self, channel_id, payload):
        from .controller import RemoteError
        from app.nurture.languages import COUNTRIES
        self._nurture_channel(channel_id)
        allowed = {'profile_id', 'country', 'language', 'topic', 'enabled'}
        if not payload or set(payload) - allowed:
            raise RemoteError('Trường cập nhật kênh không hợp lệ.')
        fields = dict(payload)
        if 'profile_id' in fields:
            profile = next((p for p in self.db.list_profiles() if p.id == fields['profile_id']), None)
            if profile is None:
                raise RemoteError('Profile không tồn tại.')
            fields['profile_name'] = profile.name
        if 'country' in fields:
            fields['country'] = str(fields['country']).upper()
            if fields['country'] not in COUNTRIES:
                raise RemoteError('Quốc gia không hợp lệ.')
        if 'enabled' in fields:
            if not isinstance(fields['enabled'], (bool, int)) or fields['enabled'] not in (0, 1):
                raise RemoteError('Trạng thái bật/tắt không hợp lệ.')
            fields['enabled'] = int(fields['enabled'])
        for name in ('topic', 'language'):
            if name in fields and not isinstance(fields[name], str):
                raise RemoteError('Nội dung phải là văn bản.')
        self.db.update_nurture_channel(channel_id, **fields)
        return dict(ok=True)

    def nurture_run_now(self, channel_id):
        self._nurture_channel(channel_id)
        self.db.update_nurture_channel(channel_id, next_run_at=0, enabled=1)
        self.set_nurture(True)
        return dict(ok=True)

    def nurture_delete(self, channel_id):
        self._nurture_channel(channel_id)
        self.db.delete_nurture_channel(channel_id)
        self.record({'type':'nurture_channel_deleted', 'channel':channel_id})
        return dict(ok=True)

    def _rename_plans(self, payload):
        from app.core.rename_items import plan_renames, DEFAULT_DATE_FORMAT
        return plan_renames(self.db.list_items(), self.db.list_profiles(),
                            fallback=str(payload.get('fallback') or ''),
                            date_format=str(payload.get('date_format') or DEFAULT_DATE_FORMAT),
                            when=payload.get('when'), only_ids=payload.get('items'))

    def rename_preview(self, payload):
        from app.core.rename_items import DATE_CHOICES, DEFAULT_DATE_FORMAT
        plans = self._rename_plans(payload)
        running = set(self.rt.running_items())
        for plan in plans:
            if plan.item_id in running:
                plan.reason = 'Mục đang chạy — bỏ qua.'
        return dict(ok=True, plans=[dict(**p.as_dict(), running=p.item_id in running) for p in plans],
                    date_choices=[dict(label=label, format=fmt) for label, fmt in DATE_CHOICES], default_format=DEFAULT_DATE_FORMAT)

    def rename_apply(self, payload):
        from app.core.rename_items import apply_renames
        with self._lock:
            result = apply_renames(self.db, self.cfg, self._rename_plans(payload),
                                   move_output=bool(payload.get('move_output', True)),
                                   running_ids=self.rt.running_items())
            self._stage_cache.clear()
            self._disk_cache.clear()
            self.record({'type':'items_renamed', **result.as_dict()})
        return dict(ok=True, **result.as_dict())
