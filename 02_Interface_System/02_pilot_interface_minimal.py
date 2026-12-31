# Blender Pilot 02 模块最小示例（Blender 5.3.1）
# 功能：1) 焦点模式隐藏非必要区域/视口最大化并可恢复  2) Draw Handler 画橙色悬浮输入框+淡出记录
#       3) Modal Operator 监听鼠标/键盘（未聚焦时 PASS_THROUGH，不抢原生操作）
# GUI 用法：Text Editor 打开本文件 Run Script，或作为插件安装；然后在 3D 视口按 F8 开关。
# headless 用法：blender -b --factory-startup -noaudio --python 本文件  -> 只跑逻辑自测并打印结果。
# 注意：橙色框的实际绘制、IME 组字、剪贴板粘贴必须在 GUI 验证（见 report.md 第 5/6 节）。
import bpy
import time

bl_info = {"name": "Pilot Interface Minimal (02)", "author": "Blender Pilot Research",
           "version": (0, 1, 0), "blender": (5, 3, 0), "category": "3D View"}

_state = {"focused_input": False, "text": "", "log": [], "snapshot": None, "pilot_mode": False}
# 顺序为 5.3.1 headless 实测结果：先关 asset_shelf/hud 再关其余 region 不报错；
# 反序会在 show_region_asset_shelf 上抛 read-only（见 report.md 实验 E7）。GUI 仍需复核。
REGION_PROPS = ("show_region_asset_shelf", "show_region_hud", "show_region_header",
                "show_region_tool_header", "show_region_toolbar", "show_region_ui", "show_gizmo")


def _safe_set(space, prop, value):
    # headless 实测：show_region_hud=True 会让 background 进程崩溃（无窗口时建 HUD region），故跳过
    if bpy.app.background and prop == "show_region_hud" and value:
        print(f"[pilot02] headless 跳过 {prop}=True（实测崩溃，GUI 需验证）")
        return
    try:
        if getattr(space, prop) != value:
            setattr(space, prop, value)
    except AttributeError as e:
        print(f"[pilot02] 设置 {prop}={value} 失败: {e}")


def find_view3d(context):
    win = context.window
    if win is None:
        return None, None, None
    for area in win.screen.areas:
        if area.type == 'VIEW_3D':
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            return area, region, area.spaces.active
    return None, None, None


def snapshot_ui(context):
    area, _region, space = find_view3d(context)
    snap = {"workspace": context.window.workspace.name if context.window else None,
            "screen": context.window.screen.name if context.window else None,
            "show_statusbar": context.window.screen.show_statusbar,
            "space": {}}
    if space is not None:
        for p in REGION_PROPS:
            snap["space"][p] = getattr(space, p)
    return snap


def hide_chrome(context):
    """隐藏视口内次级 region + 状态栏；顶栏/其余 area 靠 screen_full_area(use_hide_panels=True)。"""
    _area, _region, space = find_view3d(context)
    if space is not None:
        for p in REGION_PROPS:
            _safe_set(space, p, False)
    context.window.screen.show_statusbar = False


def restore_ui(context, snap):
    if not snap:
        return
    _area, _region, space = find_view3d(context)
    if space is not None:
        for p in REGION_PROPS:
            if p in snap.get("space", {}):
                _safe_set(space, p, snap["space"][p])
    context.window.screen.show_statusbar = snap.get("show_statusbar", True)


def toggle_pilot_mode(context):
    area, region, _space = find_view3d(context)
    if area is None:
        return {'CANCELLED'}
    if not _state["pilot_mode"]:
        _state["snapshot"] = snapshot_ui(context)
        hide_chrome(context)
        with context.temp_override(window=context.window, screen=context.window.screen,
                                   area=area, region=region):
            bpy.ops.screen.screen_full_area(use_hide_panels=True)  # 焦点模式：藏顶栏/状态栏/次级 region
        _state["pilot_mode"] = True
    else:
        with context.temp_override(window=context.window, screen=context.window.screen,
                                   area=area, region=region):
            bpy.ops.screen.screen_full_area(use_hide_panels=True)  # 再调一次切回
        restore_ui(context, _state["snapshot"])
        _state["snapshot"] = None
        _state["pilot_mode"] = False
    return {'FINISHED'}


# ---------- Draw Handler：橙色悬浮框 + 半透明淡出记录（POST_PIXEL） ----------
_shader = None
_batch_cache = {}


def _rect_batch(x, y, w, h):
    key = (round(x), round(y), round(w), round(h))
    if key not in _batch_cache:
        from gpu_extras.batch import batch_for_shader
        verts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        _batch_cache.clear()  # 只缓存当前尺寸，避免无限增长
        _batch_cache[key] = batch_for_shader(_shader, 'TRIS',
                                             {"pos": verts}, indices=[(0, 1, 2), (0, 2, 3)])
    return _batch_cache[key]


def draw_overlay():
    # 本回调只在 GUI 重绘时被调用；shader 必须在此（有 GPU 上下文时）惰性创建
    import blf
    import gpu
    global _shader
    ctx = bpy.context
    region = ctx.region
    if region is None:
        return
    if _shader is None:
        _shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    w, h = region.width, region.height
    box_w, box_h = min(720, w - 40), 44
    x, y = (w - box_w) / 2, 28
    gpu.state.blend_set('ALPHA')
    try:
        # 记录区（输入框上方，10 秒淡出）
        now = time.time()
        lines = [(t, s) for t, s in _state["log"] if now - t < 10.0][-6:]
        if lines:
            _shader.bind()
            _shader.uniform_float("color", (0.05, 0.05, 0.05, 0.45))
            _rect_batch(x, y + box_h + 8, box_w, 18 * len(lines) + 12).draw(_shader)
            blf.size(0, 14)
            for i, (t, s) in enumerate(lines):
                alpha = max(0.0, min(1.0, (10.0 - (now - t)) / 2.0))
                blf.color(0, 1, 1, 1, alpha)
                blf.position(0, x + 12, y + box_h + 16 + i * 18, 0)
                blf.draw(0, s)
        # 橙色输入框
        _shader.bind()
        _shader.uniform_float("color", (0.10, 0.07, 0.03, 0.88))
        _rect_batch(x, y, box_w, box_h).draw(_shader)
        _shader.uniform_float("color", (1.0, 0.45, 0.05, 1.0))  # 橙色边框（下沿示意）
        _rect_batch(x, y, box_w, 3).draw(_shader)
        blf.size(0, 16)
        blf.color(0, 1, 0.85, 0.7, 1)
        blf.position(0, x + 14, y + 15, 0)
        hint = _state["text"] or ("输入指令，回车发送，Esc 退出聚焦" if _state["focused_input"]
                                  else "点此框或按 Enter 聚焦输入（F8 开关 Pilot 界面）")
        blf.draw(0, hint + ("|" if _state["focused_input"] else ""))
    finally:
        gpu.state.blend_set('NONE')


class PILOT_OT_overlay_modal(bpy.types.Operator):
    """常驻 Modal：未聚焦全部 PASS_THROUGH；聚焦后接管键盘文本，鼠标在框外仍放行"""
    bl_idname = "pilot.overlay_modal"
    bl_label = "Pilot Overlay Modal"
    _handle = None
    _timer = None

    def invoke(self, context, event):
        if PILOT_OT_overlay_modal._handle is not None:
            return {'CANCELLED'}
        PILOT_OT_overlay_modal._handle = bpy.types.SpaceView3D.draw_handler_add(
            draw_overlay, (), 'WINDOW', 'POST_PIXEL')
        self._timer = context.window_manager.event_timer_add(0.5, window=context.window)
        context.window_manager.modal_handler_add(self)
        _state["log"].append((time.time(), "Pilot overlay 已启动"))
        return {'RUNNING_MODAL'}

    def _cleanup(self, context):
        if PILOT_OT_overlay_modal._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(PILOT_OT_overlay_modal._handle, 'WINDOW')
            PILOT_OT_overlay_modal._handle = None
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None

    def modal(self, context, event):
        area, region, _s = find_view3d(context)
        if event.type == 'TIMER':  # 低频重绘：仅有未淡出记录时才 tag_redraw
            if area and any(time.time() - t < 10.0 for t, _ in _state["log"]):
                area.tag_redraw()
            return {'PASS_THROUGH'}
        if event.type == 'F8' and event.value == 'PRESS':
            self._cleanup(context)
            return {'CANCELLED'}
        if not _state["focused_input"]:
            # 点击底部输入框区域 -> 聚焦；其余全部放行给原生视角/选择/移动
            if (event.type == 'LEFTMOUSE' and event.value == 'PRESS' and region
                    and event.mouse_region_y < 90):
                _state["focused_input"] = True
                if area:
                    area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
                _state["focused_input"] = True
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}
        # ---- 已聚焦：接管文本键 ----
        if event.value == 'PRESS':
            if event.type == 'ESC':
                _state["focused_input"] = False
            elif event.type in {'RET', 'NUMPAD_ENTER'}:
                _state["log"].append((time.time(), "发送: " + _state["text"]))
                _state["text"] = ""
                _state["focused_input"] = False
            elif event.type == 'BACK_SPACE':
                _state["text"] = _state["text"][:-1]
            elif event.type == 'V' and event.ctrl:  # 粘贴（GUI 验证；headless 剪贴板为空）
                _state["text"] += context.window_manager.clipboard or ""
            elif event.unicode and event.unicode.isprintable():
                # 注意：IME 组字中的拼音字母也会以 unicode 到达这里，
                # 原生文本按钮的组字/候选窗逻辑不会自动套用到自绘框（见 report 第 6 节）。
                _state["text"] += event.unicode
            if area:
                area.tag_redraw()
            return {'RUNNING_MODAL'}
        return {'RUNNING_MODAL'}


class PILOT_OT_toggle_mode(bpy.types.Operator):
    bl_idname = "pilot.toggle_mode"
    bl_label = "Toggle Pilot Interface"

    def execute(self, context):
        result = toggle_pilot_mode(context)
        if _state["pilot_mode"]:
            bpy.ops.pilot.overlay_modal('INVOKE_DEFAULT')
        return result


_classes = (PILOT_OT_overlay_modal, PILOT_OT_toggle_mode)
_keymaps = []


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if kc:
        km = kc.keymaps.new(name='3D View', space_type='VIEW_3D')
        km.keymap_items.new("pilot.toggle_mode", 'F8', 'PRESS')
        _keymaps.append((km, km.keymap_items[-1]))


def unregister():
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)


def _headless_selftest():
    print("PILOT02_SELFTEST_BEGIN")
    register()
    print("registered:", hasattr(bpy.ops.pilot, 'toggle_mode'), hasattr(bpy.ops.pilot, 'overlay_modal'))
    ctx = bpy.context
    snap = snapshot_ui(ctx)
    print("snapshot:", snap)
    hide_chrome(ctx)
    _a, _r, space = find_view3d(ctx)
    print("after_hide toolbar/header/statusbar:",
          space.show_region_toolbar, space.show_region_header, ctx.window.screen.show_statusbar)
    restore_ui(ctx, snap)
    print("after_restore toolbar/header/statusbar:",
          space.show_region_toolbar, space.show_region_header, ctx.window.screen.show_statusbar)
    print("toggle_on:", toggle_pilot_mode(ctx), "areas:", [a.type for a in ctx.window.screen.areas])
    print("toggle_off:", toggle_pilot_mode(ctx), "areas:", [a.type for a in ctx.window.screen.areas])
    handle = bpy.types.SpaceView3D.draw_handler_add(draw_overlay, (), 'WINDOW', 'POST_PIXEL')
    print("draw_handler_registered:", handle is not None)
    bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
    print("draw_handler_removed: True (回调未实际绘制，headless 无 GPU 上下文)")
    unregister()
    print("PILOT02_SELFTEST_END")


if __name__ == "__main__":
    if bpy.app.background:
        _headless_selftest()
    else:
        register()
        print("Pilot 02 minimal 已注册：在 3D 视口按 F8 开关")
