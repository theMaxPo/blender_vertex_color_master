#  ***** GPL LICENSE BLOCK *****
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program.  If not, see <http://www.gnu.org/licenses/>.
#  All rights reserved.
#  ***** GPL LICENSE BLOCK *****

# <pep8 compliant>

import bpy
import math
from array import array
from bpy.app.handlers import persistent
from bpy.props import *
from .vcm_globals import *
from .vcm_helpers import *
from .vcm_helpers import get_vcm_color_ramp_node, srgb_to_linear, linear_to_srgb, rgb_to_luminosity
from .vcm_compat import (
    BLENDER_5_0,
    USE_COLOR_ATTRIBUTES,
    get_active_vcol,
    get_or_create_vcol,
    get_paint_color_source,
    create_vcol,
    remove_vcol,
    set_active_vcol,
    vcol_exists,
    get_vcol_by_name,
    get_shader_builtin,
    has_vertex_colors,
    get_bmesh_color_layer,
)
from mathutils import Color, Vector, Matrix

# import copy # for copying data structures
import bmesh # for random color to mesh islands
import random # for random color to mesh islands

# # for gradient tool
import gpu # used for drawing lines
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils


blend_space_items = (
    ('LINEAR', "Linear", "Scene-linear (matches shaders, masks & Color Ramp)"),
    ('PERCEPTUAL', "Perceptual", "sRGB gamma (visual 50% gray, like Photoshop)"),
)

_saved_isolate_colors = None


def sync_isolate_brush_colors(context, fallback_colors=None):
    """Keep brush/unified colors in sync with Isolate mode outside the Undo stack."""
    global _saved_isolate_colors
    if context is None or not hasattr(context, "scene") or context.scene is None:
        return
    obj = getattr(context, "active_object", None)
    if obj is None or obj.type != 'MESH' or obj.mode != 'VERTEX_PAINT':
        return
    settings = getattr(context.scene, "vertex_color_master_settings", None)
    if settings is None:
        return
    brush = get_paint_color_source(context)
    if brush is None:
        return

    if get_isolated_channel_ids(get_active_vcol(obj.data)) is not None:
        if _saved_isolate_colors is None:
            if fallback_colors is not None:
                _saved_isolate_colors = fallback_colors
            else:
                _saved_isolate_colors = (tuple(brush.color), tuple(brush.secondary_color))
        v1 = settings.brush_value_isolate
        v2 = settings.brush_secondary_value_isolate
        brush.color = (v1, v1, v1)
        brush.secondary_color = (v2, v2, v2)
    else:
        saved = _saved_isolate_colors
        _saved_isolate_colors = None
        if saved is not None:
            brush.color = saved[0]
            brush.secondary_color = saved[1]
            if settings.brush_color_mode == 'RAMP':
                reset_ramp_sync_state(context)


@persistent
def vcm_undo_redo_sync_handler(scene, *args):
    sync_isolate_brush_colors(bpy.context)
    reset_ramp_sync_state(bpy.context)


@persistent
def vcm_load_post_handler(dummy, *args):
    global _saved_isolate_colors
    _saved_isolate_colors = None
    ctx = bpy.context
    reset_ramp_sync_state(ctx)
    scene = getattr(ctx, "scene", None)
    settings = getattr(scene, "vertex_color_master_settings", None) if scene is not None else None
    if settings is not None and getattr(settings, "brush_color_mode", 'COLOR') == 'RAMP':
        ensure_ramp_sync_timer()
    else:
        stop_ramp_sync_timer()


def _flip_gradient_colors(self, context):
    if not self.flip_colors:
        return
    if self.use_ramp:
        for i in range(min(self.ramp_count, len(self.ramp_stops))):
            self.ramp_stops[i].position = 1.0 - self.ramp_stops[i].position
    else:
        c1, c2 = tuple(self.start_color), tuple(self.end_color)
        self.start_color = c2
        self.end_color = c1
    self.flip_colors = False


def _load_ramp_into_op(context, op):
    ramp_node = get_vcm_color_ramp_node(context, create=False)
    if not ramp_node:
        return
    cr = ramp_node.color_ramp
    op.ramp_color_mode = cr.color_mode
    op.ramp_hue_interpolation = cr.hue_interpolation
    op.ramp_interpolation = cr.interpolation
    op.ramp_stops.clear()
    count = max(2, min(len(cr.elements), 32))
    op.ramp_count = count
    for i in range(count):
        item = op.ramp_stops.add()
        if i < len(cr.elements):
            item.position = cr.elements[i].position
            item.color = cr.elements[i].color
        else:
            item.position = 1.0
            item.color = (1.0, 1.0, 1.0, 1.0)


def _set_ramp_stops(ramp_node, stops):
    """Replace ColorRamp elements with sorted (position, rgba) stops."""
    elements = ramp_node.color_ramp.elements
    while len(elements) > 1:
        elements.remove(elements[-1])
    elements[0].position = stops[0][0]
    elements[0].color = stops[0][1]
    for pos, col in stops[1:]:
        el = elements.new(pos)
        el.color = col


def _draw_gradient_colors(col, op):
    if op.use_ramp:
        row = col.row(align=True)
        row.prop(op, "blend_space", expand=True)
        row = col.row(align=True)
        row.prop(op, "apply_alpha")
        row.prop(op, "flip_colors", text="Flip Colors", icon='FILE_REFRESH', toggle=True)
        col.separator()
        col.prop(op, "ramp_color_mode")
        if op.ramp_color_mode in {'HSV', 'HSL'}:
            col.prop(op, "ramp_hue_interpolation")
        col.prop(op, "ramp_interpolation")
        col.prop(op, "ramp_count")
        for i in range(min(op.ramp_count, len(op.ramp_stops))):
            stop = op.ramp_stops[i]
            row = col.row(align=True)
            row.prop(stop, "position", text="", slider=True)
            row.prop(stop, "color", text="")
    else:
        row = col.row(align=True)
        row.prop(op, "start_color", text="")
        row.prop(op, "end_color", text="")
        row.separator()
        row.prop(op, "flip_colors", text="", icon='FILE_REFRESH', toggle=True)
        col.prop(op, "use_hue_blend")
        row = col.row(align=True)
        row.enabled = not op.use_hue_blend
        row.prop(op, "blend_space", expand=True)


def _write_op_into_ramp(context, op):
    ramp_node = get_vcm_color_ramp_node(context, create=True)
    cr = ramp_node.color_ramp
    cr.color_mode = op.ramp_color_mode
    cr.hue_interpolation = op.ramp_hue_interpolation
    cr.interpolation = op.ramp_interpolation
    while len(op.ramp_stops) < op.ramp_count:
        default_col = op.ramp_stops[-1].color[:] if len(op.ramp_stops) > 0 else (1.0, 1.0, 1.0, 1.0)
        item = op.ramp_stops.add()
        item.position = 1.0
        item.color = default_col
    while len(op.ramp_stops) > op.ramp_count:
        op.ramp_stops.remove(len(op.ramp_stops) - 1)
    stops = sorted(((s.position, s.color[:]) for s in op.ramp_stops), key=lambda s: s[0])
    _set_ramp_stops(ramp_node, stops)


def _project_world_point(co_world, persmat, half_w, half_h):
    prj = persmat @ Vector((co_world[0], co_world[1], co_world[2], 1.0))
    if prj.w <= 0.0:
        return None
    return Vector((half_w + half_w * (prj.x / prj.w), half_h + half_h * (prj.y / prj.w)))


def _eval_ramp_samples(cr, count, perceptual=False):
    """Evaluate `count` samples from ColorRamp, optionally in perceptual sRGB space."""
    steps = max(1, count - 1)
    if not perceptual:
        return [tuple(cr.evaluate(i / steps)[:3]) + (1.0,) for i in range(steps + 1)]
    saved = [tuple(e.color) for e in cr.elements]
    try:
        for e in cr.elements:
            col = Color(e.color[:3])
            linear_to_srgb(col)
            e.color = (col.r, col.g, col.b, e.color[3])
        out = []
        for i in range(steps + 1):
            rgba = cr.evaluate(i / steps)
            col = Color(rgba[:3])
            srgb_to_linear(col)
            out.append((col.r, col.g, col.b, 1.0))
        return out
    finally:
        for e, col in zip(cr.elements, saved):
            e.color = col


class VCM_RampStop(bpy.types.PropertyGroup):
    position: FloatProperty(name="Pos", default=0.0, min=0.0, max=1.0, precision=3)
    color: FloatVectorProperty(
        name="Color",
        subtype='COLOR',
        size=4,
        default=(1.0, 1.0, 1.0, 1.0),
        min=0.0,
        max=1.0,
    )


class VCM_Point2D(bpy.types.PropertyGroup):
    x: FloatProperty(default=0.0)
    y: FloatProperty(default=0.0)


class VCM_Point3D(bpy.types.PropertyGroup):
    x: FloatProperty(default=0.0)
    y: FloatProperty(default=0.0)
    z: FloatProperty(default=0.0)


def _axis_snap(start, end, step_deg=45):
    diff = end - start
    if diff.length == 0.0:
        return end
    step_rad = math.radians(max(1, min(90, step_deg)))
    angle = round(math.atan2(diff.y, diff.x) / step_rad) * step_rad
    return start + Vector((math.cos(angle), math.sin(angle))) * diff.length


def _pick_surface_point(context, event, snap_to_targets=True):
    """Raycast onto active object and return (local_co_3d, region_2d) or (None, None)."""
    region = context.region
    rv3d = context.region_data
    coord = (event.mouse_region_x, event.mouse_region_y)
    obj = context.active_object
    mw = obj.matrix_world
    if abs(mw.determinant()) < 1e-12:
        return None, None
    mwi = mw.inverted()
    ro = mwi @ view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
    rv = mwi.to_3x3() @ view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
    success, location, _normal, face_index = obj.ray_cast(ro, rv)
    if not success:
        return None, None

    picked = location
    if snap_to_targets:
        targets = context.scene.vertex_color_master_settings.grad_snap_targets
        if targets:
            mesh = obj.data
            poly = mesh.polygons[face_index]
            candidates = []
            if 'VERTEX' in targets:
                candidates.extend(mesh.vertices[v_idx].co for v_idx in poly.vertices)
            if 'EDGE' in targets:
                pv = poly.vertices
                n = len(pv)
                for i in range(n):
                    candidates.append((mesh.vertices[pv[i]].co + mesh.vertices[pv[(i + 1) % n]].co) * 0.5)
            if 'FACE' in targets:
                candidates.append(poly.center)
            if candidates:
                picked = min(candidates, key=lambda p: (p - location).length_squared)

    region_2d = view3d_utils.location_3d_to_region_2d(region, rv3d, mw @ picked)
    return (picked.copy(), region_2d) if region_2d is not None else (None, None)


def _snap_to_geometry(context, event):
    coord = Vector((event.mouse_region_x, event.mouse_region_y))
    if not context.scene.vertex_color_master_settings.grad_snap_targets:
        return coord, False
    _loc, region_2d = _pick_surface_point(context, event, snap_to_targets=True)
    return (region_2d, True) if region_2d is not None else (coord, False)


def _barycentric_triangle_weights(p, a, b, c):
    v0 = b - a
    v1 = c - a
    v2 = p - a
    denom = v0.x * v1.y - v1.x * v0.y
    if abs(denom) < 1e-8:
        return None
    v = (v2.x * v1.y - v1.x * v2.y) / denom
    w = (v0.x * v2.y - v2.x * v0.y) / denom
    u = 1.0 - v - w
    cu, cv, cw = max(0.0, u), max(0.0, v), max(0.0, w)
    s = cu + cv + cw
    return None if s <= 0.0 else (cu / s, cv / s, cw / s)


def _draw_marker_circle(circle_shader, pos, color, radius=8, steps=16):
    pts = [Vector((pos[0] + radius * math.cos(2.0 * math.pi * i / steps),
                   pos[1] + radius * math.sin(2.0 * math.pi * i / steps))) for i in range(steps + 1)]
    batch = batch_for_shader(circle_shader, 'LINE_LOOP', {"pos": pts})
    circle_shader.bind()
    circle_shader.uniform_float("color", color)
    batch.draw(circle_shader)


def _set_modal_status(op, context, key, hint_text, items):
    if getattr(op, "_status_key", None) == key:
        return
    op._status_key = key
    ws = getattr(context, "workspace", None)
    if ws is None or not hasattr(ws, "status_text_set"):
        return
    if bpy.app.version >= (4, 3, 0):
        def draw_status(header, _ctx):
            row = header.layout.row(align=True)
            for idx, (label, icon) in enumerate(items):
                if idx > 0:
                    row.separator(factor=1.0)
                if icon:
                    row.label(text=label, icon=icon)
                else:
                    row.label(text=label)
        ws.status_text_set(draw_status)
    else:
        ws.status_text_set(hint_text)


def _cleanup_modal_overlay(op, context):
    if getattr(op, "_handle", None) is not None:
        bpy.types.SpaceView3D.draw_handler_remove(op._handle, 'WINDOW')
        op._handle = None
    if getattr(op, "_cursor_set", False):
        if getattr(context, "window", None):
            context.window.cursor_modal_restore()
        op._cursor_set = False
    ws = getattr(context, "workspace", None)
    if ws is not None and hasattr(ws, "status_text_set"):
        ws.status_text_set(None)
    op._status_key = None


def draw_gradient_callback(self, context, line_params, line_shader, circle_shader):
    
    # Draw Snap Indicator at current mouse/snap position if active
    if "snap_pos" in line_params and circle_shader:
        snap_pos = line_params["snap_pos"]
        
        radius = 10 # 10px radius
        steps = 16
        circle_points = []
        for i in range(steps+1):
            angle = (2.0 * math.pi * i) / steps
            point = Vector((snap_pos[0] + radius * math.cos(angle), snap_pos[1] + radius * math.sin(angle)))
            circle_points.append(point)
            
        snap_batch = batch_for_shader(circle_shader, 'LINE_LOOP', {"pos": circle_points})
        circle_shader.bind()
        circle_shader.uniform_float("color", (1.0, 0.5, 0.0, 1.0)) # Blender Snap Orange
        snap_batch.draw(circle_shader)
        
    if "coords" in line_params:
        a = line_params["coords"][0]
        b = line_params["coords"][1]
        ramp_cols = line_params.get("ramp_colors")
        if ramp_cols and len(ramp_cols) >= 2:
            n = len(ramp_cols) - 1
            seg_coords = []
            seg_colors = []
            for i in range(n):
                seg_coords.append(a.lerp(b, i / n))
                seg_coords.append(a.lerp(b, (i + 1) / n))
                seg_colors.append(ramp_cols[i])
                seg_colors.append(ramp_cols[i + 1])
            circle_col = ramp_cols[-1]
        else:
            seg_coords = line_params["coords"]
            seg_colors = line_params["colors"]
            circle_col = line_params["colors"][1]

        line_batch = batch_for_shader(line_shader, 'LINES', {
            "pos": seg_coords,
            "color": seg_colors})
        line_shader.bind()
        line_batch.draw(line_shader)
    
        # Only draw gradient circle if requested (and shader exists)
        if circle_shader is not None and line_params.get("is_circular", False):
            # Don't draw gradient circle if length is too small
            if (b-a).length > 2:
                radius = (b - a).length
                steps = 50
                circle_points = []
                for i in range(steps+1):
                    angle = (2.0 * math.pi * i) / steps
                    point = Vector((a.x + radius * math.cos(angle), a.y + radius * math.sin(angle)))
                    circle_points.append(point)
    
                circle_batch = batch_for_shader(circle_shader, 'LINE_LOOP', {
                    "pos": circle_points})
                circle_shader.bind()
                circle_shader.uniform_float("color", circle_col)
                circle_batch.draw(circle_shader)

    if "poly_coords" in line_params:
        pts = line_params["poly_coords"]
        if len(pts) >= 2:
            seg_coords = []
            seg_colors = []
            ramp_cols = line_params.get("ramp_colors")
            c0, c1 = line_params.get("colors", [(1, 1, 1, 1), (0, 0, 0, 1)])[:2]
            n = len(pts) - 1
            for i in range(n):
                seg_coords.append(pts[i])
                seg_coords.append(pts[i + 1])
                if ramp_cols and len(ramp_cols) >= 2:
                    i0 = min(len(ramp_cols) - 1, int(round((i / n) * (len(ramp_cols) - 1))))
                    i1 = min(len(ramp_cols) - 1, int(round(((i + 1) / n) * (len(ramp_cols) - 1))))
                    seg_colors.append(ramp_cols[i0])
                    seg_colors.append(ramp_cols[i1])
                else:
                    t0, t1 = i / n, (i + 1) / n
                    seg_colors.append(tuple(c0[k] + (c1[k] - c0[k]) * t0 for k in range(4)))
                    seg_colors.append(tuple(c0[k] + (c1[k] - c0[k]) * t1 for k in range(4)))
            batch = batch_for_shader(line_shader, 'LINES', {"pos": seg_coords, "color": seg_colors})
            line_shader.bind()
            batch.draw(line_shader)
        if circle_shader is not None:
            for p in pts:
                _draw_marker_circle(circle_shader, p, (1.0, 1.0, 1.0, 0.9), radius=5, steps=12)

    if "tri_coords" in line_params:
        pts = line_params["tri_coords"]
        cols = line_params.get("tri_colors", [(1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1)])
        if len(pts) >= 2:
            seg_coords = []
            seg_colors = []
            pairs = [(0, 1)] if len(pts) == 2 else [(0, 1), (1, 2), (2, 0)]
            for i, j in pairs:
                seg_coords.extend((pts[i], pts[j]))
                seg_colors.extend((cols[i], cols[j]))
            batch = batch_for_shader(line_shader, 'LINES', {"pos": seg_coords, "color": seg_colors})
            line_shader.bind()
            batch.draw(line_shader)
        if circle_shader is not None:
            for i, p in enumerate(pts):
                _draw_marker_circle(circle_shader, p, cols[i], radius=6, steps=12)

    if "poly3d_coords" in line_params:
        obj = context.active_object
        pts3 = line_params["poly3d_coords"]
        if obj is not None and obj.type == 'MESH' and pts3:
            mw = obj.matrix_world
            proj = [view3d_utils.location_3d_to_region_2d(context.region, context.region_data, mw @ p) for p in pts3]
            ramp_cols = line_params.get("ramp_colors")
            c0, c1 = line_params.get("colors", [(1, 1, 1, 1), (0, 0, 0, 1)])[:2]
            n = len(pts3) - 1
            seg_coords = []
            seg_colors = []
            if n >= 1:
                for i in range(n):
                    p0, p1 = proj[i], proj[i + 1]
                    if p0 is None or p1 is None:
                        continue
                    seg_coords.extend((p0, p1))
                    if ramp_cols and len(ramp_cols) >= 2:
                        i0 = min(len(ramp_cols) - 1, int(round((i / n) * (len(ramp_cols) - 1))))
                        i1 = min(len(ramp_cols) - 1, int(round(((i + 1) / n) * (len(ramp_cols) - 1))))
                        seg_colors.extend((ramp_cols[i0], ramp_cols[i1]))
                    else:
                        t0, t1 = i / n, (i + 1) / n
                        seg_colors.append(tuple(c0[k] + (c1[k] - c0[k]) * t0 for k in range(4)))
                        seg_colors.append(tuple(c0[k] + (c1[k] - c0[k]) * t1 for k in range(4)))
            if seg_coords:
                batch = batch_for_shader(line_shader, 'LINES', {"pos": seg_coords, "color": seg_colors})
                line_shader.bind()
                batch.draw(line_shader)
            if circle_shader is not None:
                for p in proj:
                    if p is not None:
                        _draw_marker_circle(circle_shader, p, (1.0, 0.85, 0.2, 0.95), radius=5, steps=12)


# This function from a script by Bartosz Styperek with modifications by me
# Circular gradient based on code submitted by RylauChelmi
class VERTEXCOLORMASTER_OT_Gradient(bpy.types.Operator):
    """Draw a line with the mouse to paint a vertex color gradient"""
    bl_idname = "paint.vcm_gradient"
    bl_label = "VCM Gradient Tool"
    bl_description = "Paint vertex color gradient."
    bl_options = {"REGISTER", "UNDO"}

    _handle = None

    line_shader = None
    circle_shader = None

    start_color: FloatVectorProperty(
        name="Start Color",
        subtype='COLOR',
        default=[1.0, 0.0, 0.0],
        min=0.0, max=1.0,
        description="Start color of the gradient."
    )

    end_color: FloatVectorProperty(
        name="End Color",
        subtype='COLOR',
        default=[0.0, 1.0, 0.0],
        min=0.0, max=1.0,
        description="End color of the gradient."
    )

    circular_gradient: BoolProperty(
        name="Circular Gradient",
        description="Paint a circular gradient",
        default=False
    )

    use_hue_blend: BoolProperty(
        name="Use Hue Blend",
        description="Gradually blend start and end colors using full hue range instead of simple blend",
        default=False
    )

    blend_space: EnumProperty(
        name="Space",
        items=blend_space_items,
        default='LINEAR',
        description="Linear: matches shaders & Color Ramp. Perceptual: sRGB, even B/W midpoint"
    )

    apply_alpha: BoolProperty(
        name="Apply Alpha",
        description="Write Color Ramp alpha values into the vertex color alpha channel",
        default=False
    )

    flip_colors: BoolProperty(
        name="Flip",
        description="Swap start/end colors (or mirror Color Ramp stops)",
        default=False,
        options={'SKIP_SAVE'},
        update=_flip_gradient_colors
    )

    bias: FloatProperty(
        name="Bias",
        default=0.0,
        min=-1.0,
        max=1.0,
        precision=3,
        step=1,
        options={'SKIP_SAVE'},
        description="Shift gradient midpoint (0 = even, >0 = earlier, <0 = later)"
    )

    use_ramp: BoolProperty(default=False, options={'HIDDEN'})

    # Stored in operator RNA so F9 Redo works across camera moves, Undo/Redo, and regions
    start_point: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    end_point: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    region_size: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    view_matrix: FloatVectorProperty(size=16, options={'HIDDEN', 'SKIP_SAVE'})
    has_line: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    # Mirror Color Ramp in operator RNA properties so F9 Redo never resets on Undo rollback
    ramp_color_mode: EnumProperty(
        name="Color Mode",
        items=[('RGB', "RGB", ""), ('HSV', "HSV", ""), ('HSL', "HSL", "")],
        default='RGB'
    )
    ramp_hue_interpolation: EnumProperty(
        name="Hue",
        items=[('NEAR', "Near", ""), ('FAR', "Far", ""), ('CW', "CW", ""), ('CCW', "CCW", "")],
        default='NEAR'
    )
    ramp_interpolation: EnumProperty(
        name="Interpolation",
        items=[
            ('EASE', "Ease", ""),
            ('CARDINAL', "Cardinal", ""),
            ('LINEAR', "Linear", ""),
            ('B_SPLINE', "B-Spline", ""),
            ('CONSTANT', "Constant", ""),
        ],
        default='LINEAR'
    )
    ramp_count: IntProperty(default=2, min=2, max=32, name="Stops")
    ramp_stops: CollectionProperty(type=VCM_RampStop)

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "circular_gradient")
        col.prop(self, "bias", slider=True)
        _draw_gradient_colors(col, self)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    @staticmethod
    def paint_gradient(context, obj, region, rv3d, start_point, end_point, start_color, end_color,
                       circular_gradient=False, use_hue_blend=False, use_ramp=False,
                       perceptual_blend=False, apply_alpha=False, persmat=None, region_size=None,
                       bias=0.0):
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)

        start_2d = Vector((start_point.x, start_point.y))
        grad_vec = Vector((end_point.x - start_point.x, end_point.y - start_point.y))
        grad_len = grad_vec.length
        if grad_len == 0.0:
            return
        grad_len_sq = grad_len * grad_len

        use_saved_proj = persmat is not None and region_size is not None and region_size[0] > 0 and region_size[1] > 0
        if use_saved_proj:
            half_w = region_size[0] * 0.5
            half_h = region_size[1] * 0.5

        mw = obj.matrix_world
        vert_mask = mesh.use_paint_mask_vertex
        vert_t = {}
        for vi, vert in enumerate(mesh.vertices):
            if vert_mask and not vert.select:
                continue
            co_world = mw @ vert.co
            if use_saved_proj:
                pos_2d = _project_world_point(co_world, persmat, half_w, half_h)
                if pos_2d is None:
                    continue
            else:
                pos = view3d_utils.location_3d_to_region_2d(region, rv3d, co_world)
                if pos is None:
                    continue
                pos_2d = Vector((pos.x, pos.y))

            delta = pos_2d - start_2d
            vert_t[vi] = (delta.length / grad_len) if circular_gradient else (delta.dot(grad_vec) / grad_len_sq)

        apply_gradient_from_t(
            context, mesh, vcol, vert_t, start_color, end_color,
            use_hue_blend=use_hue_blend,
            use_ramp=use_ramp,
            perceptual_blend=perceptual_blend,
            apply_alpha=apply_alpha,
            bias=bias,
            respect_face_mask=True,
        )

    def paintVerts(self, context, start_point, end_point, start_color, end_color,
                   circular_gradient=False, use_hue_blend=False, use_ramp=None,
                   perceptual_blend=None, apply_alpha=None, bias=None):
        settings = context.scene.vertex_color_master_settings
        persmat = None
        region_size = None
        if self.has_line and self.region_size[0] > 0 and self.region_size[1] > 0:
            vm = self.view_matrix
            persmat = Matrix((vm[0:4], vm[4:8], vm[8:12], vm[12:16]))
            region_size = (self.region_size[0], self.region_size[1])
        is_isolated = get_isolated_channel_ids(get_active_vcol(context.active_object.data)) is not None
        VERTEXCOLORMASTER_OT_Gradient.paint_gradient(
            context,
            context.active_object,
            context.region,
            context.region_data,
            start_point,
            end_point,
            start_color,
            end_color,
            circular_gradient=circular_gradient,
            use_hue_blend=use_hue_blend,
            use_ramp=((not is_isolated) and settings.brush_color_mode == 'RAMP') if use_ramp is None else use_ramp,
            perceptual_blend=(self.blend_space == 'PERCEPTUAL') if perceptual_blend is None else perceptual_blend,
            apply_alpha=self.apply_alpha if apply_alpha is None else apply_alpha,
            persmat=persmat,
            region_size=region_size,
            bias=self.bias if bias is None else bias,
        )

    def axis_snap(self, start, end, step_deg=45):
        return _axis_snap(start, end, step_deg)

    def snap_to_geometry(self, context, event):
        return _snap_to_geometry(context, event)

    def _update_status_bar(self, context, geo_snap, angle_snap, step_deg, started):
        key = (geo_snap, angle_snap, step_deg, started)
        if getattr(self, "_status_key", None) == key:
            return
        self._status_key = key
        ws = getattr(context, "workspace", None)
        if ws is None or not hasattr(ws, "status_text_set"):
            return
        mode_text = "Circular Gradient" if self.circular_gradient else "Linear Gradient"
        lmb_text = "Apply" if started else "Start"
        geo_text = "Geo Snap: ON" if geo_snap else "Geo Snap: OFF"
        angle_text = "Angle {0}°: {1}".format(step_deg, "ON" if angle_snap else "OFF")
        if bpy.app.version >= (4, 3, 0):
            def draw_status(header, _ctx):
                row = header.layout.row(align=True)
                row.label(text=mode_text)
                row.separator(factor=1.5)
                row.label(text=lmb_text, icon='MOUSE_LMB')
                row.separator(factor=1.0)
                row.label(text=geo_text, icon='EVENT_CTRL')
                row.separator(factor=1.0)
                row.label(text=angle_text, icon='EVENT_SHIFT')
                if started:
                    row.separator(factor=1.0)
                    row.label(text="Orbit", icon='MOUSE_MMB')
                row.separator(factor=1.0)
                row.label(text="Cancel", icon='EVENT_ESC')
            ws.status_text_set(draw_status)
        else:
            orbit = " | MMB: Orbit" if started else ""
            ws.status_text_set("{0} | LMB: {1} | Ctrl: {2} | Shift: {3}{4} | RMB/Esc: Cancel".format(
                mode_text, lmb_text, geo_text, angle_text, orbit))

    def cancel(self, context):
        if self._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._handle, 'WINDOW')
            self._handle = None
        if getattr(self, "_cursor_set", False):
            if getattr(context, "window", None):
                context.window.cursor_modal_restore()
            self._cursor_set = False
        ws = getattr(context, "workspace", None)
        if ws is not None and hasattr(ws, "status_text_set"):
            ws.status_text_set(None)
        self._status_key = None

    def modal(self, context, event):
        context.area.tag_redraw()
        settings = context.scene.vertex_color_master_settings
        do_geo_snap = settings.grad_snap_geometry_enabled ^ event.ctrl
        do_angle_snap = settings.grad_snap_angle_enabled ^ event.shift
        self._update_status_bar(
            context, do_geo_snap, do_angle_snap, settings.grad_snap_angle_step, "coords" in self.line_params
        )

        snap_pos = None
        if do_geo_snap:
            pos, hit = self.snap_to_geometry(context, event)
            if hit:
                snap_pos = pos
                self.line_params["snap_pos"] = snap_pos
            elif "snap_pos" in self.line_params:
                del self.line_params["snap_pos"]
        elif "snap_pos" in self.line_params:
            del self.line_params["snap_pos"]

        # Phase 1: Start Point not set (Waiting for first click)
        if "coords" not in self.line_params:
            if event.type == 'LEFTMOUSE':
                start_point = snap_pos if snap_pos is not None else Vector((event.mouse_region_x, event.mouse_region_y))

                brush = get_paint_color_source(context)
                if brush is None:
                    self.cancel(context)
                    return {'CANCELLED'}
                self.start_color = brush.color
                self.end_color = brush.secondary_color

                self.line_params["coords"] = [start_point, start_point]
                self.line_params["colors"] = [brush.color[:] + (1.0,),
                                              brush.secondary_color[:] + (1.0,)]
                is_isolated = get_isolated_channel_ids(get_active_vcol(context.active_object.data)) is not None
                self.use_ramp = (not is_isolated) and (settings.brush_color_mode == 'RAMP')
                if self.use_ramp:
                    ramp_node = get_vcm_color_ramp_node(context, create=False)
                    if ramp_node:
                        self.line_params["ramp_colors"] = _eval_ramp_samples(
                            ramp_node.color_ramp, 32, perceptual=(self.blend_space == 'PERCEPTUAL')
                        )

            elif event.type in {'RIGHTMOUSE', 'ESC'}:
                self.cancel(context)
                return {'CANCELLED'}

        # Phase 2: Start Point set (Dragging to set End Point)
        else:
            if event.type in {'MOUSEMOVE', 'LEFTMOUSE'}:
                start_point = self.line_params["coords"][0]
                if snap_pos is not None:
                    end_point = snap_pos
                else:
                    end_point = Vector((event.mouse_region_x, event.mouse_region_y))
                    if do_angle_snap:
                        end_point = self.axis_snap(start_point, end_point, settings.grad_snap_angle_step)

                self.line_params["coords"][1] = end_point

                if event.type == 'LEFTMOUSE' and end_point != start_point:
                    self.cancel(context)

                    # Save line and view matrix in operator RNA so F9 Redo stays locked to the mesh
                    self.start_point = (start_point.x, start_point.y)
                    self.end_point = (end_point.x, end_point.y)
                    self.region_size = (context.region.width, context.region.height)
                    m = context.region_data.perspective_matrix
                    self.view_matrix = [m[i][j] for i in range(4) for j in range(4)]
                    self.has_line = True

                    if self.use_ramp:
                        _load_ramp_into_op(context, self)

                    return self.execute(context)

            elif event.type in {'RIGHTMOUSE', 'ESC'}:
                self.cancel(context)
                return {'CANCELLED'}

        # Allow camera navigation
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.has_line:
            return {'CANCELLED'}
        start_point = Vector((self.start_point[0], self.start_point[1]))
        end_point = Vector((self.end_point[0], self.end_point[1]))
        start_color = list(self.start_color)
        end_color = list(self.end_color)

        isolate = get_isolated_channel_ids(get_active_vcol(context.active_object.data))
        use_hue_blend = self.use_hue_blend
        if isolate is not None:
            start_color = [rgb_to_luminosity(start_color)] * 3
            end_color = [rgb_to_luminosity(end_color)] * 3
            use_hue_blend = False

        use_ramp = self.use_ramp and (isolate is None)
        if use_ramp:
            _write_op_into_ramp(context, self)
            endpoints = read_ramp_endpoints(context)
            brush = get_paint_color_source(context)
            if endpoints is not None and brush is not None:
                brush.color, brush.secondary_color = endpoints
            reset_ramp_sync_state(context)

        self.paintVerts(context, start_point, end_point, start_color, end_color,
                        self.circular_gradient, use_hue_blend, use_ramp=use_ramp)

        return {'FINISHED'}

    def invoke(self, context, event):
        if context.area.type == 'VIEW_3D':
            self.bias = 0.0
            self.flip_colors = False
            if self.line_shader is None:
                type(self).line_shader = get_shader_builtin('SMOOTH_COLOR')
            if self.circle_shader is None:
                type(self).circle_shader = get_shader_builtin('UNIFORM_COLOR')

            # Initialize params immediately (for snap indicator)
            self.line_params = {
                "is_circular": self.circular_gradient
            }
            
            # Add draw handler immediately (Always pass circle_shader for snapping indicator)
            args = (self, context, self.line_params, self.line_shader, self.circle_shader)
            self._handle = bpy.types.SpaceView3D.draw_handler_add(draw_gradient_callback, args, 'WINDOW', 'POST_PIXEL')
            self._status_key = None
            self._cursor_set = False
            if getattr(context, "window", None):
                context.window.cursor_modal_set('CROSSHAIR')
                self._cursor_set = True
            settings = context.scene.vertex_color_master_settings
            self._update_status_bar(
                context, settings.grad_snap_geometry_enabled, settings.grad_snap_angle_enabled,
                settings.grad_snap_angle_step, False
            )

            context.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        else:
            self.report({'WARNING'}, "View3D not found, cannot run operator")
            return {'CANCELLED'}


# Partly based on code by Bartosz Styperek
class VERTEXCOLORMASTER_OT_RandomizeMeshIslandColors(bpy.types.Operator):
    """Assign random colors to separate mesh islands"""
    bl_idname = 'paint.vcm_randomize_mesh_island_colors'
    bl_label = 'VCM Randomize Island Colors'
    bl_options = {'REGISTER', 'UNDO'}

    random_seed: IntProperty(
        name="Random Seed",
        description="Seed for the randomization. Change this value to get different random colors.",
        default=1,
        min=1,
        max=1000
    )

    randomize_hue: BoolProperty(
        name="Randmize Hue",
        description="Randomize Hue",
        default=True
    )

    randomize_saturation: BoolProperty(
        name="Randmize Saturation",
        description="Randomize Saturation",
        default=False
    )

    randomize_value: BoolProperty(
        name="Randmize Value",
        description="Randomize Value",
        default=False
    )

    base_hue: FloatProperty(
        name="Hue",
        description="When not randomized, the hue will be set to this value.",
        default=0.0,
        min=0.0,
        max=1.0
    )

    base_saturation: FloatProperty(
        name="Saturation",
        description="When not randomized, the saturation will be set to this value.",
        default=1.0,
        min=0.0,
        max=1.0
    )

    base_value: FloatProperty(
        name="Value",
        description="When not randomized, the value will be set to this value.",
        default=1.0,
        min=0.0,
        max=1.0
    )

    order_based: BoolProperty(
        name="Order Based",
        description="The colors assigned will be based on the number of islands. Not truly random, but maximum color separation.",
        default=False
    )

    merge_similar: BoolProperty(
        name="Merge Similar",
        description="Use the same color for similar parts of the mesh (determined by equal face count).",
        default=False
    )

    # Use custom UI for better showing randomization parameters
    def draw(self, context):
        layout = self.layout

        layout.label(text="Randomization Parameters")

        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, 'randomize_hue', text="Randomize")
        row.prop(self, 'base_hue', text="H", slider=True)
        row = col.row(align=True)
        row.prop(self, 'randomize_saturation', text="Randomize")
        row.prop(self, 'base_saturation', text="S", slider=True)
        row = col.row(align=True)
        row.prop(self, 'randomize_value', text="Randomize")
        row.prop(self, 'base_value', text="V", slider=True)

        col = layout.column(align=True)
        col.prop(self, 'merge_similar')
        row = col.row()
        row.prop(self, 'order_based')
        row.enabled = not self.merge_similar
        col.prop(self, 'random_seed', text="Seed")


    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        mesh = context.active_object.data
        random.seed(self.random_seed)
        vcol = get_or_create_vcol(mesh)
        domain = vcol.domain if USE_COLOR_ATTRIBUTES else 'CORNER'
        is_point = domain == 'POINT'

        bpy.ops.object.mode_set(mode='EDIT', toggle=False)

        bm = bmesh.from_edit_mesh(mesh)
        bm.faces.ensure_lookup_table()
        color_layer = get_bmesh_color_layer(bm, vcol.name, domain)
        if color_layer is None:
            bpy.ops.object.mode_set(mode='VERTEX_PAINT', toggle=False)
            self.report({'ERROR'}, "Active color attribute could not be accessed.")
            return {'CANCELLED'}

        # Find all islands in the mesh
        mesh_islands = []
        hidden_faces = [f for f in bm.faces if f.hide]
        selected_faces = [f for f in bm.faces if f.select]
        faces = selected_faces if mesh.use_paint_mask or mesh.use_paint_mask_vertex else [f for f in bm.faces if not f.hide]

        bpy.ops.mesh.select_all(action="DESELECT")

        while len(faces) > 0:
            # Select linked faces to find island
            faces[0].select_set(True)
            bpy.ops.mesh.select_linked()
            mesh_islands.append([f for f in faces if f.select])
            # Hide the island and update faces
            bpy.ops.mesh.hide(unselected=False)
            faces = [f for f in faces if not f.hide]

        bpy.ops.mesh.reveal()
        for f in hidden_faces:
            f.hide = True  

        island_colors = {} # Island face count : Random color pairs

        # Used for setting hue with order based color assignment
        separationDiff = 1.0 if len(mesh_islands) == 0 else 1.0 / len(mesh_islands)

        # If we are in isolate mode, this is used to force greyscale
        isolate = get_isolated_channel_ids(get_active_vcol(context.active_object.data))

        for index, island in enumerate(mesh_islands):
            color = Color((1, 0, 0)) # (0, 1, 1) HSV

            # Determine color based on settings
            if self.merge_similar:
                face_count = len(island)
                if face_count in island_colors.keys():
                    color = island_colors[face_count]
                else:
                    if isolate is not None:
                        v = random.random()
                        color = Color((v, v, v))
                        island_colors[face_count] = color
                    else:
                        color.h = random.random() if self.randomize_hue else self.base_hue
                        color.s = random.random() if self.randomize_saturation else self.base_saturation
                        color.v = random.random() if self.randomize_value else self.base_value
                        island_colors[face_count] = color
            else:
                if isolate is not None:
                    v = index * separationDiff if self.order_based else random.random()
                    color = Color((v, v, v))
                else:
                    if self.order_based:
                        color.h = index * separationDiff if self.randomize_hue else self.base_hue
                        color.s = index * separationDiff if self.randomize_saturation else self.base_saturation
                        color.v = index * separationDiff if self.randomize_value else self.base_value
                    else:
                        color.h = random.random() if self.randomize_hue else self.base_hue
                        color.s = random.random() if self.randomize_saturation else self.base_saturation
                        color.v = random.random() if self.randomize_value else self.base_value

            # Set island colors
            if is_point:
                seen = set()
                for face in island:
                    for vert in face.verts:
                        if vert in seen:
                            continue
                        seen.add(vert)
                        new_color = vert[color_layer]
                        new_color[:3] = color
                        vert[color_layer] = new_color
            else:
                for face in island:
                    for loop in face.loops:
                        new_color = loop[color_layer]
                        new_color[:3] = color
                        loop[color_layer] = new_color

        # Restore selection
        for f in selected_faces:
            f.select = True

        bmesh.update_edit_mesh(mesh)
        bpy.ops.object.mode_set(mode='VERTEX_PAINT', toggle=False)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_RandomizeMeshIslandColorsPerChannel(bpy.types.Operator):
    """Assign random values per active channel to separate mesh islands"""
    bl_idname = 'paint.vcm_randomize_mesh_island_colors_per_channel'
    bl_label = 'VCM Randomize Island Colors Per Channel'
    bl_options = {'REGISTER', 'UNDO'}

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to enable.",
        default={'R', 'G', 'B'},
    )

    random_seed: IntProperty(
        name="Random Seed",
        description="Seed for the randomization. Change this value to get different random values.",
        default=1,
        min=1,
        max=1000
    )

    merge_similar: BoolProperty(
        name="Merge Similar",
        description="Use the same values for similar parts of the mesh (determined by equal face count).",
        default=False
    )

    value_min: FloatProperty(
        name="Min",
        default=0,
        min=0,
        max=1
    )

    value_max: FloatProperty(
        name="Max",
        default=1,
        min=0,
        max=1
    )

    # Use custom UI for better showing randomization parameters
    def draw(self, context):
        layout = self.layout
        
        layout.label(text="Affected Channels")

        col = layout.column()
        row = col.row(align=True)
        row.prop(self, 'active_channels')

        layout.label(text="Randomization Parameters")

        layout.prop(self, 'merge_similar')
        layout.prop(self, 'random_seed', text="Seed")
        layout.prop(self, 'value_min', text="Min", slider=True)
        layout.prop(self, 'value_max', text="Max", slider=True)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        self.active_channels = settings.active_channels
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        isolate = get_isolated_channel_ids(get_active_vcol(mesh))
        if isolate is not None:
            self.report({'ERROR'}, "Randomise Islands Per Channel does not work in isolate mode")
            return {'CANCELLED'}

        rgba_mask = get_active_channel_mask(self.active_channels)
        random.seed(self.random_seed)
        if not set_island_colors_per_channel(mesh, rgba_mask, self.merge_similar, self.value_min, self.value_max):
            self.report({'ERROR'}, "Active color attribute domain is not supported for island randomization.")
            return {'CANCELLED'}

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_BlurChannel(bpy.types.Operator):
    """Blur values of a particular channel"""
    bl_idname = 'paint.vcm_blur_channel'
    bl_label = 'VCM Blur Channel'
    bl_options = {'REGISTER', 'UNDO'}

    factor: FloatProperty(
        name="Factor",
        description="Amount of blur to apply.",
        default=0.5,
        min=0.0,
        max=1.0
    )  

    iterations: IntProperty(
        name="Iterations",
        description="Number of iterations to blur values.",
        default=1,
        min=1,
        max=200
    ) 

    expand: FloatProperty(
        name="Expand/Contract",
        description="Alter how the blur affects the distribution of dark/light values.",
        default=0.0,
        min=-1.0,
        max=1.0
    ) 

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        isolate = get_isolated_channel_ids(vcol)

        if isolate is None:
            self.report({'ERROR'}, "Blur only works with an isolated channel")
            return {'CANCELLED'}

        vgroup_id = 'vcm_temp_weights'
        vgroup = obj.vertex_groups.new(name=vgroup_id)
        obj.vertex_groups.active_index = vgroup.index

        channel_idx = channel_id_to_idx(isolate[1])
        color_to_weights(obj, vcol, channel_idx, vgroup.index)

        bpy.ops.object.mode_set(mode='WEIGHT_PAINT', toggle=False)
        bpy.ops.object.vertex_group_smooth(
            group_select_mode='ACTIVE',
            factor=self.factor,
            repeat=self.iterations,
            expand=self.expand
        )
        bpy.ops.object.mode_set(mode='VERTEX_PAINT', toggle=False)

        weights_to_color(mesh, vgroup.index, vcol, channel_idx, all_channels=True)

        obj.vertex_groups.remove(vgroup)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_ColorToUVs(bpy.types.Operator):
    """Copy vertex color channel to UVs"""
    bl_idname = 'paint.vcm_color_to_uvs'
    bl_label = 'VCM Color to UVs'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        if is_point_domain(vi['src_vcol']):
            self.report({'ERROR'}, "Color to UVs requires a Face Corner color attribute.")
            return {'CANCELLED'}

        mesh = context.active_object.data
        u_idx = 0
        v_idx = 1
        color_to_uvs(mesh, vi['src_vcol'], vi['dst_uv'], u_idx, v_idx)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_UVsToColor(bpy.types.Operator):
    """Copy UVs to vertex color channel"""
    bl_idname = 'paint.vcm_uvs_to_color'
    bl_label = 'VCM UVs to Color'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        if is_point_domain(vi['dst_vcol']):
            self.report({'ERROR'}, "UVs to Color requires a Face Corner color attribute.")
            return {'CANCELLED'}

        mesh = context.active_object.data
        u_idx = 0
        v_idx = 1
        uvs_to_color(mesh, vi['src_uv'], vi['dst_vcol'], u_idx, v_idx)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_NormalsToColor(bpy.types.Operator):
    """Copy Custom Normals to vertex color channel"""
    bl_idname = 'paint.vcm_normals_to_color'
    bl_label = 'VCM Normals to Color'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=False, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        if is_point_domain(vi['dst_vcol']):
            self.report({'ERROR'}, "Normals to Color requires a Face Corner color attribute.")
            return {'CANCELLED'}

        obj = context.active_object
        normals = get_custom_normals(obj)
        normals_to_color(obj.data, normals, vi['dst_vcol'])

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_ColorToNormals(bpy.types.Operator):
    """Copy vertex color channel to custom normals"""
    bl_idname = 'paint.vcm_color_to_normals'
    bl_label = 'VCM Color to Normals'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=False)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        if is_point_domain(vi['src_vcol']):
            self.report({'ERROR'}, "Color to Normals requires a Face Corner color attribute.")
            return {'CANCELLED'}

        mesh = context.active_object.data
        color_to_normals(mesh, vi['src_vcol'])

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_ColorToWeights(bpy.types.Operator):
    """Copy vertex color channel to vertex group weights"""
    bl_idname = 'paint.vcm_color_to_weights'
    bl_label = 'VCM Color to Weights'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        obj = context.active_object
        color_to_weights(obj, vi['src_vcol'], vi['src_channel_idx'], vi['dst_vgroup_idx'])

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_WeightsToColor(bpy.types.Operator):
    """Copy vertex group weights to vertex color channel"""
    bl_idname = 'paint.vcm_weights_to_color'
    bl_label = 'VCM Weights to color'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        mesh = context.active_object.data
        weights_to_color(mesh, vi['src_vgroup_idx'],
                         vi['dst_vcol'], vi['dst_channel_idx'])

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_RgbToGrayscale(bpy.types.Operator):
    """Convert the RGB color of a vertex color layer to a grayscale value"""
    bl_idname = 'paint.vcm_rgb_to_grayscale'
    bl_label = 'VCM RGB to grayscale'
    bl_options = {'REGISTER', 'UNDO'}

    all_channels: bpy.props.BoolProperty(
        name="All Channels",
        default=True,
        description="Put the grayscale value into all channels of the destination."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        mesh = context.active_object.data
        if not convert_rgb_to_luminosity(
            mesh, vi['src_vcol'], vi['dst_vcol'], vi['dst_channel_idx'], self.all_channels):
            self.report({'ERROR'}, "Src and Dst color layers have different domains.")
            return {'CANCELLED'}

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_CopyChannel(bpy.types.Operator):
    """Copy or swap channel data from one channel to another"""
    bl_idname = 'paint.vcm_copy_channel'
    bl_label = 'VCM Copy channel data'
    bl_options = {'REGISTER', 'UNDO'}

    swap_channels: bpy.props.BoolProperty(
        name="Swap Channels",
        default=False,
        description="Swap source and destination channels instead of copying."
    )

    all_channels: bpy.props.BoolProperty(
        name="All Channels",
        default=False,
        description="Put the copied value into all channels of the destination."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        mesh = context.active_object.data
        if not copy_channel(mesh, vi['src_vcol'], vi['dst_vcol'], vi['src_channel_idx'],
                            vi['dst_channel_idx'], self.swap_channels, self.all_channels):
            self.report({'ERROR'}, "Src and Dst color layers have different domains.")
            return {'CANCELLED'}

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_BlendChannels(bpy.types.Operator):
    """Blend source and destination channels (result is saved in destination)"""
    bl_idname = 'paint.vcm_blend_channels'
    bl_label = 'VCM Blend Channels'
    bl_options = {'REGISTER', 'UNDO'}

    blend_mode: bpy.props.EnumProperty(
        name="Blend Mode",
        items=channel_blend_mode_items,
        description="Blending operation used when the Src and Dst channels are blended.",
        default='ADD'
    )

    result_channel_id: EnumProperty(
        name="Result Channel",
        items=channel_items,
        description="Use this channel instead of the Dst."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        self.result_channel_id = settings.dst_channel_id
        return self.execute(context)

    def execute(self, context):
        vi = get_validated_input(context, get_src=True, get_dst=True)

        if vi['error'] is not None:
            self.report({'ERROR'}, vi['error'])
            return {'CANCELLED'}

        mesh = context.active_object.data
        result_channel_idx = channel_id_to_idx(self.result_channel_id)
        if not blend_channels(mesh, vi['src_vcol'], vi['dst_vcol'], vi['src_channel_idx'],
                              vi['dst_channel_idx'], result_channel_idx, self.blend_mode):
            self.report({'ERROR'}, "Src and Dst color layers have different domains.")
            return {'CANCELLED'}

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_Fill(bpy.types.Operator):
    """Fill the active vertex color channel(s)"""
    bl_idname = 'paint.vcm_fill'
    bl_label = 'VCM Fill'
    bl_options = {'REGISTER', 'UNDO'}

    value: FloatProperty(
        name="Value",
        description="Value to fill active channel(s) with.",
        default=1.0,
        min=0.0,
        max=1.0
    )

    fill_with_color: BoolProperty(
        name="Fill with Color",
        description="Ignore active channels and fill with an RGB color",
        default=False
    )

    fill_color: FloatVectorProperty(
        name="Fill Color",
        subtype='COLOR',
        default=[1.0,1.0,1.0],
        description="Color to fill vertex color data with."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        settings = context.scene.vertex_color_master_settings

        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        isolate_mode = get_isolated_channel_ids(vcol) is not None

        if self.fill_with_color or isolate_mode:
            active_channels = ['R', 'G', 'B']
            color = [self.value] * 4 if isolate_mode else self.fill_color
            fill_selected(mesh, vcol, color, active_channels)
        else:
            color = [self.value] * 4
            fill_selected(mesh, vcol, color, settings.active_channels)

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout

        row = layout.row()
        row.prop(self, 'value', slider=True)
        row = layout.row()
        row.prop(self, 'fill_with_color')
        if self.fill_with_color:
            row = layout.row()
            row.prop(self, 'fill_color', text="")


class VERTEXCOLORMASTER_OT_Invert(bpy.types.Operator):
    """Invert active vertex color channel(s)"""
    bl_idname = 'paint.vcm_invert'
    bl_label = 'VCM Invert'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        self.active_channels = settings.active_channels
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        active_channels = self.active_channels if get_isolated_channel_ids(vcol) is None else {'R', 'G', 'B'}

        invert_selected(mesh, vcol, active_channels)

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        row = layout.row()
        row.label(text="Active Channels:")
        row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Posterize(bpy.types.Operator):
    """Posterize active vertex color channel(s)"""
    bl_idname = 'paint.vcm_posterize'
    bl_label = 'VCM Posterize'
    bl_options = {'REGISTER', 'UNDO'}

    steps: bpy.props.IntProperty(
        name="Steps",
        default=2,
        min=2,
        max=256,
        description="Number of different grayscale values for posterization of active channel(s)."
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        self.active_channels = settings.active_channels
        return self.execute(context)

    def execute(self, context):
        # using posterize(), 2 steps -> 3 tones, but best to have 2 steps -> 2 tones
        steps = self.steps - 1

        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        active_channels = self.active_channels if get_isolated_channel_ids(vcol) is None else {'R', 'G', 'B'}

        posterize_selected(mesh, vcol, steps, active_channels)

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "steps")
        
        col.separator()
        row = col.row()
        row.label(text="Active Channels:")
        row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Remap(bpy.types.Operator):
    """Remap active vertex color channel(s)"""
    bl_idname = 'paint.vcm_remap'
    bl_label = 'VCM Remap'
    bl_options = {'REGISTER', 'UNDO'}

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to enable.",
        default={'R', 'G', 'B'},
    )

    min0: FloatProperty(
        default=0,
        min=0,
        max=1,
        precision=3,
        step=1
    )

    max0: FloatProperty(
        default=1,
        min=0,
        max=1,
        precision=3,
        step=1
    )

    min1: FloatProperty(
        default=0,
        min=0,
        max=1,
        precision=3,
        step=1
    )

    max1: FloatProperty(
        default=1,
        min=0,
        max=1,
        precision=3,
        step=1
    )
    
    isolate_mode: BoolProperty(
        default=False,
    )

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)

        if not self.isolate_mode:
            row = col.row()
            row.label(text="Channels:")
            row.prop(self, 'active_channels', expand=True)

        split = col.split(factor=0.22, align=True)
        split.label(text="In")
        row = split.row(align=True)
        row.prop(self, 'min0', text="Min", slider=True)
        row.prop(self, 'max0', text="Max", slider=True)

        split = col.split(factor=0.22, align=True)
        split.label(text="Out")
        row = split.row(align=True)
        row.prop(self, 'min1', text="Min", slider=True)
        row.prop(self, 'max1', text="Max", slider=True)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings

        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        self.isolate_mode = True if get_isolated_channel_ids(vcol) is not None else False
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        remap_selected(mesh, vcol, self.min0, self.max0, self.min1, self.max1, self.active_channels)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_EditBrushSettings(bpy.types.Operator):
    """Set vertex paint brush settings"""
    bl_idname = 'paint.vcm_edit_brush_settings'
    bl_label = 'VCM Edit Brush Settings'
    bl_options = {'REGISTER', 'UNDO'}

    blend_mode: EnumProperty(
        name='Blend Mode',
        default='MIX',
        items=brush_blend_mode_items,
        description="Blending method to use when painting with the brush."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        vp = context.tool_settings.vertex_paint
        brush = vp.brush if vp else None
        if brush is None:
            return {'CANCELLED'}
        
        # For blur, we need to use the blur tool if available
        if self.blend_mode == 'BLUR':
            # Try to use blur operator directly
            try:
                bpy.ops.wm.tool_set_by_id(name="builtin_brush.Blur")
            except RuntimeError:
                # Fallback: just set blend mode
                brush.blend = 'BLUR'
        else:
            # Set blend mode on current brush
            brush.blend = self.blend_mode
        
        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_IsolateChannel(bpy.types.Operator):
    """Isolate a specific channel to paint in grayscale"""
    bl_idname = 'paint.vcm_isolate_channel'
    bl_label = 'VCM Isolate Channel'
    bl_options = {'REGISTER', 'UNDO'}

    src_channel_id: EnumProperty(
        name="Source Channel",
        items=channel_items,
        description="Source (Src) color channel."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        settings = context.scene.vertex_color_master_settings
        obj = context.active_object
        mesh = obj.data

        if not has_vertex_colors(mesh):
            self.report({'ERROR'}, "Mesh has no vertex color layer to isolate.")
            return {'CANCELLED'}

        vcol = get_active_vcol(mesh)
        if vcol is None:
            self.report({'ERROR'}, "Mesh has no active vertex color layer to isolate.")
            return {'CANCELLED'}
        if get_isolated_channel_ids(vcol) is not None:
            self.report({'ERROR'}, "Already in isolate mode. Apply or Discard first.")
            return {'CANCELLED'}

        iso_vcol_id = "{0}_{1}_{2}".format(isolate_mode_name_prefix, self.src_channel_id, vcol.name)
        if vcol_exists(mesh, iso_vcol_id):
            error = "{0} Channel has already been isolated to {1}. Apply or Discard before isolating again.".format(self.src_channel_id, iso_vcol_id)
            self.report({'ERROR'}, error)
            return {'CANCELLED'}

        iso_domain = vcol.domain if USE_COLOR_ATTRIBUTES else 'CORNER'
        iso_vcol = create_vcol(mesh, name=iso_vcol_id, domain=iso_domain)
        channel_idx = channel_id_to_idx(self.src_channel_id)

        if not copy_channel(mesh, vcol, iso_vcol, channel_idx, channel_idx, dst_all_channels=True, alpha_mode='FILL'):
            remove_vcol(mesh, iso_vcol)
            self.report({'ERROR'}, "Failed to copy isolated channel.")
            return {'CANCELLED'}

        brush = get_paint_color_source(context)
        fallback = None
        if brush is not None:
            settings.brush_color = brush.color
            settings.brush_secondary_color = brush.secondary_color
            fallback = (tuple(settings.brush_color), tuple(settings.brush_secondary_color))

        set_active_vcol(mesh, iso_vcol)
        sync_isolate_brush_colors(context, fallback_colors=fallback)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_ApplyIsolatedChannel(bpy.types.Operator):
    """Apply isolated channel back to the vertex color layer it came from"""
    bl_idname = 'paint.vcm_apply_isolated'
    bl_label = "VCM Apply Isolated Channel"
    bl_options = {'REGISTER', 'UNDO'}

    discard: BoolProperty(
        name="Discard Changes",
        default=False,
        description="Discard changes to the isolated channel instead of applying them."
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is not None and obj.type == 'MESH' and obj.mode == 'VERTEX_PAINT' and has_vertex_colors(obj.data):
            return get_isolated_channel_ids(get_active_vcol(obj.data)) is not None
        return False

    def execute(self, context):
        mesh = context.active_object.data
        iso_vcol = get_active_vcol(mesh)
        vcol_info = get_isolated_channel_ids(iso_vcol)
        if vcol_info is None:
            return {'CANCELLED'}
        orig_vcol = get_vcol_by_name(mesh, vcol_info[0])

        if self.discard:
            if orig_vcol is not None:
                set_active_vcol(mesh, orig_vcol)
            remove_vcol(mesh, iso_vcol)
            sync_isolate_brush_colors(context)
            return {'FINISHED'}

        if orig_vcol is None:
            error = "Mesh has no vertex color layer named '{0}'. Was it renamed or deleted?".format(vcol_info[0])
            self.report({'ERROR'}, error)
            return {'CANCELLED'}

        channel_idx = channel_id_to_idx(vcol_info[1])
        if not copy_channel(mesh, iso_vcol, orig_vcol, 0, channel_idx):
            self.report({'ERROR'}, "Isolated and target color layers have different domains.")
            return {'CANCELLED'}

        set_active_vcol(mesh, orig_vcol)
        remove_vcol(mesh, iso_vcol)
        sync_isolate_brush_colors(context)

        return {'FINISHED'}


class VERTEXCOLORMASTER_OT_GradientFromSelection(bpy.types.Operator):
    """Paint a gradient from selected vertices/faces outward along the surface or in 3D space"""
    bl_idname = 'paint.vcm_gradient_from_selection'
    bl_label = 'VCM Selection Gradient'
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(
        name="Mode",
        items=(
            ('SURFACE', "Surface", "Geodesic distance along mesh edges (weighted Dijkstra)"),
            ('LINEAR', "Linear 3D", "Straight-line 3D distance to nearest selected vertex (KDTree)"),
        ),
        default='SURFACE',
    )
    max_dist: FloatProperty(
        name="Max Distance",
        default=0.0,
        min=0.0,
        soft_max=10.0,
        description="0 = auto-normalize to farthest vertex; >0 = explicit world-space distance"
    )
    smooth: IntProperty(
        name="Smooth",
        default=0,
        min=0,
        max=10,
        description="Laplacian smoothing passes on the distance field"
    )
    flip_colors: BoolProperty(
        name="Flip",
        description="Swap start/end colors (or mirror Color Ramp stops)",
        default=False,
        options={'SKIP_SAVE'},
        update=_flip_gradient_colors
    )
    bias: FloatProperty(
        name="Bias",
        default=0.0,
        min=-1.0,
        max=1.0,
        precision=3,
        step=1,
        options={'SKIP_SAVE'},
        description="Shift gradient midpoint (0 = even, >0 = earlier, <0 = later)"
    )
    blend_space: EnumProperty(name="Space", items=blend_space_items, default='LINEAR')
    start_color: FloatVectorProperty(name="Start Color", subtype='COLOR', default=[0.0, 0.0, 0.0], min=0.0, max=1.0)
    end_color: FloatVectorProperty(name="End Color", subtype='COLOR', default=[1.0, 1.0, 1.0], min=0.0, max=1.0)
    use_hue_blend: BoolProperty(name="Use Hue Blend", default=False)
    apply_alpha: BoolProperty(name="Apply Alpha", default=False)
    use_ramp: BoolProperty(default=False, options={'HIDDEN'})
    ramp_color_mode: EnumProperty(
        name="Color Mode",
        items=[('RGB', "RGB", ""), ('HSV', "HSV", ""), ('HSL', "HSL", "")],
        default='RGB'
    )
    ramp_hue_interpolation: EnumProperty(
        name="Hue",
        items=[('NEAR', "Near", ""), ('FAR', "Far", ""), ('CW', "CW", ""), ('CCW', "CCW", "")],
        default='NEAR'
    )
    ramp_interpolation: EnumProperty(
        name="Interpolation",
        items=[
            ('EASE', "Ease", ""), ('CARDINAL', "Cardinal", ""),
            ('LINEAR', "Linear", ""), ('B_SPLINE', "B-Spline", ""), ('CONSTANT', "Constant", ""),
        ],
        default='LINEAR'
    )
    ramp_count: IntProperty(default=2, min=2, max=32, name="Stops")
    ramp_stops: CollectionProperty(type=VCM_RampStop)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        mesh = context.active_object.data
        if not get_seed_vertices(mesh):
            self.report({'WARNING'}, "Select seed vertices or faces first (Paint Mask or Edit Mode).")
            return {'CANCELLED'}
        vcol = get_or_create_vcol(mesh)
        self._original_colors = store_vcol_colors(mesh, vcol)
        settings = context.scene.vertex_color_master_settings
        self.bias = 0.0
        self.flip_colors = False
        is_isolated = get_isolated_channel_ids(vcol) is not None
        self.use_ramp = (not is_isolated) and (settings.brush_color_mode == 'RAMP')
        brush = get_paint_color_source(context)
        if brush is not None:
            self.start_color = brush.color
            self.end_color = brush.secondary_color
        if self.use_ramp:
            _load_ramp_into_op(context, self)
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        seeds = get_seed_vertices(mesh)
        if not seeds:
            self.report({'WARNING'}, "Select seed vertices or faces first (Paint Mask or Edit Mode).")
            return {'CANCELLED'}
        vcol = get_or_create_vcol(mesh)
        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)
        isolate = get_isolated_channel_ids(vcol)
        use_ramp = self.use_ramp and (isolate is None)
        if use_ramp:
            _write_op_into_ramp(context, self)
            endpoints = read_ramp_endpoints(context)
            brush = get_paint_color_source(context)
            if endpoints is not None and brush is not None:
                brush.color, brush.secondary_color = endpoints
            reset_ramp_sync_state(context)

        start_color = list(self.start_color)
        end_color = list(self.end_color)
        use_hue_blend = self.use_hue_blend
        if isolate is not None:
            start_color = [rgb_to_luminosity(start_color)] * 3
            end_color = [rgb_to_luminosity(end_color)] * 3
            use_hue_blend = False

        vert_t = compute_selection_gradient_t(obj, seeds, mode=self.mode,
                                              max_dist=self.max_dist, smooth_iters=self.smooth)
        apply_gradient_from_t(
            context, mesh, vcol, vert_t, start_color, end_color,
            use_hue_blend=use_hue_blend,
            use_ramp=use_ramp,
            perceptual_blend=(self.blend_space == 'PERCEPTUAL'),
            apply_alpha=self.apply_alpha,
            bias=self.bias,
            respect_face_mask=False,
        )
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "mode", expand=True)
        row = col.row(align=True)
        row.prop(self, "max_dist", slider=True)
        row.prop(self, "smooth", slider=True)
        col.prop(self, "bias", slider=True)
        _draw_gradient_colors(col, self)


class VERTEXCOLORMASTER_OT_AmbientOcclusion(bpy.types.Operator):
    """Bake fast BVH raycast Ambient Occlusion into vertex colors"""
    bl_idname = 'paint.vcm_ambient_occlusion'
    bl_label = 'VCM Ambient Occlusion'
    bl_options = {'REGISTER', 'UNDO'}

    samples: IntProperty(
        name="Samples",
        default=24,
        min=4,
        max=128,
        description="Cosine-weighted Fibonacci hemisphere rays per vertex"
    )
    distance: FloatProperty(
        name="Distance",
        default=1.0,
        min=0.001,
        max=100.0,
        soft_max=10.0,
        precision=3,
        description="World-space occlusion ray distance"
    )
    strength: FloatProperty(
        name="Strength",
        default=1.0,
        min=0.0,
        max=2.0,
        precision=2
    )
    gamma: FloatProperty(
        name="Gamma",
        default=1.0,
        min=0.1,
        max=4.0,
        precision=2
    )
    smooth: IntProperty(
        name="Smooth",
        default=0,
        min=0,
        max=10,
        description="Edge-neighbor smoothing passes"
    )
    two_sided: BoolProperty(
        name="Two Sided",
        default=False,
        description="Trace both front and back hemispheres (useful for thin leaves/cloth)"
    )
    blend_mode: EnumProperty(
        name="Blend",
        items=(
            ('REPLACE', "Replace", "Overwrite target channels with AO"),
            ('MULTIPLY', "Multiply", "Multiply existing colors by AO"),
        ),
        default='REPLACE'
    )
    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        default={'R', 'G', 'B'},
    )
    isolate_mode: BoolProperty(default=False)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        settings = context.scene.vertex_color_master_settings
        self._original_colors = store_vcol_colors(mesh, vcol)
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        # Auto-size ray distance from object world-space bounding box diagonal
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        xs = [p.x for p in corners]
        ys = [p.y for p in corners]
        zs = [p.z for p in corners]
        diag = math.sqrt((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2 + (max(zs) - min(zs)) ** 2)
        if diag > 0.0:
            self.distance = max(0.01, diag * 0.25)
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)
        ao = compute_vertex_ao(
            obj,
            samples=self.samples,
            distance=self.distance,
            strength=self.strength,
            gamma=self.gamma,
            smooth_iters=self.smooth,
            two_sided=self.two_sided,
        )
        apply_ao_to_vcol(mesh, vcol, ao, self.active_channels, blend_mode=self.blend_mode)
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "samples", slider=True)
        row.prop(self, "distance", slider=True)
        row = col.row(align=True)
        row.prop(self, "strength", slider=True)
        row.prop(self, "gamma", slider=True)
        row = col.row(align=True)
        row.prop(self, "smooth", slider=True)
        row.prop(self, "two_sided")
        row = col.row(align=True)
        row.prop(self, "blend_mode", expand=True)
        if not self.isolate_mode:
            row = col.row()
            row.label(text="Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_PolylineGradient(bpy.types.Operator):
    """Click multiple points to paint a gradient along (or outward from) a polyline"""
    bl_idname = 'paint.vcm_polyline_gradient'
    bl_label = 'VCM Polyline Gradient'
    bl_options = {'REGISTER', 'UNDO'}

    _handle = None
    line_shader = None
    circle_shader = None

    mode: EnumProperty(
        name="Mode",
        items=(
            ('ALONG', "Along Path", "Gradient runs from start to end of the polyline"),
            ('RIBBON', "Ribbon / Outward", "Gradient radiates outward from the polyline"),
        ),
        default='ALONG',
    )
    width: FloatProperty(
        name="Width (px)",
        default=0.0,
        min=0.0,
        soft_max=500.0,
        description="Ribbon falloff width in pixels (0 = 25% of polyline length)"
    )
    start_color: FloatVectorProperty(name="Start Color", subtype='COLOR', default=[1.0, 0.0, 0.0], min=0.0, max=1.0)
    end_color: FloatVectorProperty(name="End Color", subtype='COLOR', default=[0.0, 1.0, 0.0], min=0.0, max=1.0)
    use_hue_blend: BoolProperty(name="Use Hue Blend", default=False)
    blend_space: EnumProperty(name="Space", items=blend_space_items, default='LINEAR')
    apply_alpha: BoolProperty(name="Apply Alpha", default=False)
    flip_colors: BoolProperty(name="Flip", default=False, options={'SKIP_SAVE'}, update=_flip_gradient_colors)
    bias: FloatProperty(name="Bias", default=0.0, min=-1.0, max=1.0, precision=3, step=1, options={'SKIP_SAVE'})
    use_ramp: BoolProperty(default=False, options={'HIDDEN'})
    points: CollectionProperty(type=VCM_Point2D)
    region_size: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    view_matrix: FloatVectorProperty(size=16, options={'HIDDEN', 'SKIP_SAVE'})
    ramp_color_mode: EnumProperty(name="Color Mode", items=[('RGB', "RGB", ""), ('HSV', "HSV", ""), ('HSL', "HSL", "")], default='RGB')
    ramp_hue_interpolation: EnumProperty(name="Hue", items=[('NEAR', "Near", ""), ('FAR', "Far", ""), ('CW', "CW", ""), ('CCW', "CCW", "")], default='NEAR')
    ramp_interpolation: EnumProperty(name="Interpolation", items=[('EASE', "Ease", ""), ('CARDINAL', "Cardinal", ""), ('LINEAR', "Linear", ""), ('B_SPLINE', "B-Spline", ""), ('CONSTANT', "Constant", "")], default='LINEAR')
    ramp_count: IntProperty(default=2, min=2, max=32, name="Stops")
    ramp_stops: CollectionProperty(type=VCM_RampStop)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def cancel(self, context):
        _cleanup_modal_overlay(self, context)

    def _refresh_status(self, context, geo, ang, step):
        npts = len(self._pts)
        items = [
            ("Polyline ({0})".format(npts), None),
            ("Add Point", 'MOUSE_LMB'),
            ("Apply", 'EVENT_RETURN' if bpy.app.version >= (4, 3, 0) else None) if npts >= 2 else ("Need 2+ pts", None),
            ("Geo: " + ("ON" if geo else "OFF"), 'EVENT_CTRL'),
            ("Angle {0}°: {1}".format(step, "ON" if ang else "OFF"), 'EVENT_SHIFT'),
            ("Undo Pt", 'EVENT_BACKSPACE' if bpy.app.version >= (4, 3, 0) else None),
            ("Cancel", 'EVENT_ESC'),
        ]
        hint = "Polyline ({0}) | LMB: Add | Enter/RMB: Apply | Backspace: Undo | Ctrl: Geo {1} | Shift: Angle {2} | Esc: Cancel".format(
            npts, "ON" if geo else "OFF", "ON" if ang else "OFF")
        _set_modal_status(self, context, (npts, geo, ang, step), hint, items)

    def invoke(self, context, event):
        if context.area.type != 'VIEW_3D':
            return {'CANCELLED'}
        brush = get_paint_color_source(context)
        if brush is None:
            return {'CANCELLED'}
        settings = context.scene.vertex_color_master_settings
        self.bias = 0.0
        self.flip_colors = False
        self.start_color = brush.color
        self.end_color = brush.secondary_color
        is_iso = get_isolated_channel_ids(get_active_vcol(context.active_object.data)) is not None
        self.use_ramp = (not is_iso) and (settings.brush_color_mode == 'RAMP')
        self._pts = []
        if self.line_shader is None:
            type(self).line_shader = get_shader_builtin('SMOOTH_COLOR')
        if self.circle_shader is None:
            type(self).circle_shader = get_shader_builtin('UNIFORM_COLOR')
        self.line_params = {"colors": [brush.color[:] + (1.0,), brush.secondary_color[:] + (1.0,)], "poly_coords": []}
        if self.use_ramp:
            rn = get_vcm_color_ramp_node(context, create=False)
            if rn:
                self.line_params["ramp_colors"] = _eval_ramp_samples(rn.color_ramp, 32, perceptual=(self.blend_space == 'PERCEPTUAL'))
        args = (self, context, self.line_params, self.line_shader, self.circle_shader)
        self._handle = bpy.types.SpaceView3D.draw_handler_add(draw_gradient_callback, args, 'WINDOW', 'POST_PIXEL')
        self._status_key = None
        self._cursor_set = False
        if getattr(context, "window", None):
            context.window.cursor_modal_set('CROSSHAIR')
            self._cursor_set = True
        self._refresh_status(context, settings.grad_snap_geometry_enabled, settings.grad_snap_angle_enabled, settings.grad_snap_angle_step)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        self.cancel(context)
        self.points.clear()
        for p in self._pts:
            item = self.points.add()
            item.x, item.y = p.x, p.y
        self.region_size = (context.region.width, context.region.height)
        m = context.region_data.perspective_matrix
        self.view_matrix = [m[i][j] for i in range(4) for j in range(4)]
        if self.use_ramp:
            _load_ramp_into_op(context, self)
        return self.execute(context)

    def modal(self, context, event):
        context.area.tag_redraw()
        settings = context.scene.vertex_color_master_settings
        geo = settings.grad_snap_geometry_enabled ^ event.ctrl
        ang = settings.grad_snap_angle_enabled ^ event.shift
        snap_pos = None
        if geo:
            pos, hit = _snap_to_geometry(context, event)
            if hit:
                snap_pos = pos
                self.line_params["snap_pos"] = snap_pos
            else:
                self.line_params.pop("snap_pos", None)
        else:
            self.line_params.pop("snap_pos", None)

        cur = snap_pos if snap_pos is not None else Vector((event.mouse_region_x, event.mouse_region_y))
        if snap_pos is None and ang and self._pts:
            cur = _axis_snap(self._pts[-1], cur, settings.grad_snap_angle_step)
        self.line_params["poly_coords"] = self._pts + [cur]
        self._refresh_status(context, geo, ang, settings.grad_snap_angle_step)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if len(self._pts) < 32 and (not self._pts or (cur - self._pts[-1]).length > 1.0):
                self._pts.append(cur.copy())
        elif event.type == 'BACK_SPACE' and event.value == 'PRESS' and self._pts:
            self._pts.pop()
        elif event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if len(self._pts) >= 2:
                return self._finish(context)
        elif event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            if len(self._pts) >= 2:
                return self._finish(context)
            self.cancel(context)
            return {'CANCELLED'}
        elif event.type == 'ESC':
            self.cancel(context)
            return {'CANCELLED'}
        elif event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if len(self.points) < 2 or self.region_size[0] <= 0 or self.region_size[1] <= 0:
            return {'CANCELLED'}
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        isolate = get_isolated_channel_ids(vcol)
        use_ramp = self.use_ramp and (isolate is None)
        if use_ramp:
            _write_op_into_ramp(context, self)
            endpoints = read_ramp_endpoints(context)
            brush = get_paint_color_source(context)
            if endpoints is not None and brush is not None:
                brush.color, brush.secondary_color = endpoints
            reset_ramp_sync_state(context)

        vm = self.view_matrix
        persmat = Matrix((vm[0:4], vm[4:8], vm[8:12], vm[12:16]))
        hw, hh = self.region_size[0] * 0.5, self.region_size[1] * 0.5
        mw = obj.matrix_world
        vert_mask = mesh.use_paint_mask_vertex
        pts_2d = []
        vis = []
        for vi, v in enumerate(mesh.vertices):
            if vert_mask and not v.select:
                continue
            p2 = _project_world_point(mw @ v.co, persmat, hw, hh)
            if p2 is not None:
                pts_2d.append(p2)
                vis.append(vi)
        poly = [Vector((p.x, p.y)) for p in self.points]
        proj_t = project_points_to_polyline_t(pts_2d, poly, mode=self.mode, width=self.width)
        vert_t = {vis[i]: t for i, t in proj_t.items()}

        sc = list(self.start_color)
        ec = list(self.end_color)
        use_hue = self.use_hue_blend
        if isolate is not None:
            sc = [rgb_to_luminosity(sc)] * 3
            ec = [rgb_to_luminosity(ec)] * 3
            use_hue = False
        apply_gradient_from_t(
            context, mesh, vcol, vert_t, sc, ec,
            use_hue_blend=use_hue, use_ramp=use_ramp,
            perceptual_blend=(self.blend_space == 'PERCEPTUAL'),
            apply_alpha=self.apply_alpha, bias=self.bias, respect_face_mask=True,
        )
        return {'FINISHED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "mode", expand=True)
        if self.mode == 'RIBBON':
            col.prop(self, "width", slider=True)
        col.prop(self, "bias", slider=True)
        _draw_gradient_colors(col, self)


class VERTEXCOLORMASTER_OT_TriangleGradient(bpy.types.Operator):
    """Click three points to blend three colors with barycentric weights"""
    bl_idname = 'paint.vcm_triangle_gradient'
    bl_label = 'VCM 3-Point Color Gradient'
    bl_options = {'REGISTER', 'UNDO'}

    _handle = None
    line_shader = None
    circle_shader = None

    color_a: FloatVectorProperty(name="A", subtype='COLOR', default=[1.0, 0.0, 0.0], min=0.0, max=1.0)
    color_b: FloatVectorProperty(name="B", subtype='COLOR', default=[0.0, 1.0, 0.0], min=0.0, max=1.0)
    color_c: FloatVectorProperty(name="C", subtype='COLOR', default=[0.0, 0.0, 1.0], min=0.0, max=1.0)
    blend_space: EnumProperty(name="Space", items=blend_space_items, default='LINEAR')
    pt_a: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    pt_b: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    pt_c: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    region_size: FloatVectorProperty(size=2, options={'HIDDEN', 'SKIP_SAVE'})
    view_matrix: FloatVectorProperty(size=16, options={'HIDDEN', 'SKIP_SAVE'})
    has_tri: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def cancel(self, context):
        _cleanup_modal_overlay(self, context)

    def invoke(self, context, event):
        if context.area.type != 'VIEW_3D':
            return {'CANCELLED'}
        brush = get_paint_color_source(context)
        if brush is not None:
            self.color_a = brush.color
            self.color_b = brush.secondary_color
            self.color_c = (1.0, 1.0, 1.0)
        self._pts = []
        if self.line_shader is None:
            type(self).line_shader = get_shader_builtin('SMOOTH_COLOR')
        if self.circle_shader is None:
            type(self).circle_shader = get_shader_builtin('UNIFORM_COLOR')
        self.line_params = {
            "tri_coords": [],
            "tri_colors": [tuple(self.color_a) + (1.0,), tuple(self.color_b) + (1.0,), tuple(self.color_c) + (1.0,)],
        }
        args = (self, context, self.line_params, self.line_shader, self.circle_shader)
        self._handle = bpy.types.SpaceView3D.draw_handler_add(draw_gradient_callback, args, 'WINDOW', 'POST_PIXEL')
        self._status_key = None
        self._cursor_set = False
        if getattr(context, "window", None):
            context.window.cursor_modal_set('CROSSHAIR')
            self._cursor_set = True
        _set_modal_status(self, context, (0,), "3-Point Gradient | LMB: Point 1/3 | Ctrl: Geo | Esc: Cancel",
                          [("3-Point (1/3)", None), ("Pick", 'MOUSE_LMB'), ("Geo", 'EVENT_CTRL'), ("Cancel", 'EVENT_ESC')])
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        context.area.tag_redraw()
        settings = context.scene.vertex_color_master_settings
        geo = settings.grad_snap_geometry_enabled ^ event.ctrl
        snap_pos = None
        if geo:
            pos, hit = _snap_to_geometry(context, event)
            if hit:
                snap_pos = pos
                self.line_params["snap_pos"] = snap_pos
            else:
                self.line_params.pop("snap_pos", None)
        else:
            self.line_params.pop("snap_pos", None)
        cur = snap_pos if snap_pos is not None else Vector((event.mouse_region_x, event.mouse_region_y))
        self.line_params["tri_coords"] = self._pts + [cur]
        n = len(self._pts)
        _set_modal_status(self, context, (n, geo),
                          "3-Point ({0}/3) | LMB: Pick | Ctrl: Geo {1} | Esc: Cancel".format(n + 1, "ON" if geo else "OFF"),
                          [("3-Point ({0}/3)".format(n + 1), None), ("Pick", 'MOUSE_LMB'),
                           ("Geo: " + ("ON" if geo else "OFF"), 'EVENT_CTRL'), ("Cancel", 'EVENT_ESC')])

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._pts.append(cur.copy())
            if len(self._pts) == 3:
                self.cancel(context)
                self.pt_a = (self._pts[0].x, self._pts[0].y)
                self.pt_b = (self._pts[1].x, self._pts[1].y)
                self.pt_c = (self._pts[2].x, self._pts[2].y)
                self.region_size = (context.region.width, context.region.height)
                m = context.region_data.perspective_matrix
                self.view_matrix = [m[i][j] for i in range(4) for j in range(4)]
                self.has_tri = True
                return self.execute(context)
        elif event.type in {'RIGHTMOUSE', 'ESC'}:
            self.cancel(context)
            return {'CANCELLED'}
        elif event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.has_tri or self.region_size[0] <= 0 or self.region_size[1] <= 0:
            return {'CANCELLED'}
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        vm = self.view_matrix
        persmat = Matrix((vm[0:4], vm[4:8], vm[8:12], vm[12:16]))
        hw, hh = self.region_size[0] * 0.5, self.region_size[1] * 0.5
        a, b, c = Vector(self.pt_a[:]), Vector(self.pt_b[:]), Vector(self.pt_c[:])
        mw = obj.matrix_world
        vert_w = {}
        for vi, v in enumerate(mesh.vertices):
            p2 = _project_world_point(mw @ v.co, persmat, hw, hh)
            if p2 is not None:
                w = _barycentric_triangle_weights(p2, a, b, c)
                if w is not None:
                    vert_w[vi] = w
        if not vert_w:
            self.report({'WARNING'}, "Triangle points are collinear.")
            return {'CANCELLED'}
        apply_triangle_gradient(mesh, vcol, vert_w, self.color_a, self.color_b, self.color_c,
                                perceptual_blend=(self.blend_space == 'PERCEPTUAL'))
        return {'FINISHED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "color_a", text="")
        row.prop(self, "color_b", text="")
        row.prop(self, "color_c", text="")
        row = col.row(align=True)
        row.prop(self, "blend_space", expand=True)


class VERTEXCOLORMASTER_OT_ShapeGradient(bpy.types.Operator):
    """Apply Axis, Cylindrical, Radial, Light, Rim, or Boundary/Seam gradient"""
    bl_idname = 'paint.vcm_shape_gradient'
    bl_label = 'VCM Shape Gradient'
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(
        name="Mode",
        items=(
            ('AXIS', "Axis", "Linear gradient along X/Y/Z axis"),
            ('CYLINDRICAL', "Cylindrical", "Angle wrap around chosen axis"),
            ('RADIAL', "Radial", "Distance outward from chosen axis"),
            ('DIRECTIONAL', "Light", "Fake directional shading dot(normal, dir)"),
            ('RIM', "Rim", "Silhouette Fresnel from view angle"),
            ('BOUNDARY', "Boundary", "Geodesic distance from open edges / UV seams"),
        ),
        default='AXIS',
    )
    space: EnumProperty(name="Space", items=[('LOCAL', "Local", ""), ('WORLD', "World", "")], default='LOCAL')
    axis: EnumProperty(name="Axis", items=[('X', "X", ""), ('Y', "Y", ""), ('Z', "Z", "")], default='Z')
    angle_offset: FloatProperty(name="Offset (°)", default=0.0, min=-180.0, max=180.0)
    light_dir: FloatVectorProperty(name="Light Dir", size=3, default=(0.0, 0.0, 1.0), subtype='DIRECTION')
    view_dir: FloatVectorProperty(size=3, default=(0.0, 0.0, 1.0), options={'HIDDEN', 'SKIP_SAVE'})
    power: FloatProperty(name="Power", default=1.5, min=0.1, max=8.0)
    boundary_source: EnumProperty(
        name="Source",
        items=[('BOUNDARY', "Open Edges", ""), ('SEAM', "UV Seams", ""), ('BOTH', "Both", "")],
        default='BOTH',
    )
    max_dist: FloatProperty(name="Max Dist", default=0.0, min=0.0, soft_max=10.0)
    smooth: IntProperty(name="Smooth", default=0, min=0, max=10)
    start_color: FloatVectorProperty(name="Start Color", subtype='COLOR', default=[0.0, 0.0, 0.0], min=0.0, max=1.0)
    end_color: FloatVectorProperty(name="End Color", subtype='COLOR', default=[1.0, 1.0, 1.0], min=0.0, max=1.0)
    use_hue_blend: BoolProperty(name="Use Hue Blend", default=False)
    blend_space: EnumProperty(name="Space", items=blend_space_items, default='LINEAR')
    apply_alpha: BoolProperty(name="Apply Alpha", default=False)
    flip_colors: BoolProperty(name="Flip", default=False, options={'SKIP_SAVE'}, update=_flip_gradient_colors)
    bias: FloatProperty(name="Bias", default=0.0, min=-1.0, max=1.0, precision=3, step=1, options={'SKIP_SAVE'})
    use_ramp: BoolProperty(default=False, options={'HIDDEN'})
    ramp_color_mode: EnumProperty(name="Color Mode", items=[('RGB', "RGB", ""), ('HSV', "HSV", ""), ('HSL', "HSL", "")], default='RGB')
    ramp_hue_interpolation: EnumProperty(name="Hue", items=[('NEAR', "Near", ""), ('FAR', "Far", ""), ('CW', "CW", ""), ('CCW', "CCW", "")], default='NEAR')
    ramp_interpolation: EnumProperty(name="Interpolation", items=[('EASE', "Ease", ""), ('CARDINAL', "Cardinal", ""), ('LINEAR', "Linear", ""), ('B_SPLINE', "B-Spline", ""), ('CONSTANT', "Constant", "")], default='LINEAR')
    ramp_count: IntProperty(default=2, min=2, max=32, name="Stops")
    ramp_stops: CollectionProperty(type=VCM_RampStop)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        obj = context.active_object
        vcol = get_or_create_vcol(obj.data)
        self.bias = 0.0
        self.flip_colors = False
        self.use_ramp = (get_isolated_channel_ids(vcol) is None) and (settings.brush_color_mode == 'RAMP')
        brush = get_paint_color_source(context)
        if brush is not None:
            self.start_color = brush.color
            self.end_color = brush.secondary_color
        rv3d = getattr(context, "region_data", None)
        if rv3d is not None and hasattr(rv3d, "view_rotation"):
            vd = rv3d.view_rotation @ Vector((0.0, 0.0, 1.0))
            self.view_dir = (vd.x, vd.y, vd.z)
        if self.use_ramp:
            _load_ramp_into_op(context, self)
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        isolate = get_isolated_channel_ids(vcol)
        use_ramp = self.use_ramp and (isolate is None)
        if use_ramp:
            _write_op_into_ramp(context, self)
            endpoints = read_ramp_endpoints(context)
            brush = get_paint_color_source(context)
            if endpoints is not None and brush is not None:
                brush.color, brush.secondary_color = endpoints
            reset_ramp_sync_state(context)
        vert_t = compute_shape_gradient_t(
            obj, mode=self.mode, axis=self.axis, space=self.space,
            angle_offset=self.angle_offset, light_dir=self.light_dir,
            view_dir=self.view_dir, power=self.power,
            boundary_source=self.boundary_source, max_dist=self.max_dist,
            smooth_iters=self.smooth,
        )
        if not vert_t:
            self.report({'WARNING'}, "No vertices/edges found for this gradient mode.")
            return {'CANCELLED'}
        sc = list(self.start_color)
        ec = list(self.end_color)
        use_hue = self.use_hue_blend
        if isolate is not None:
            sc = [rgb_to_luminosity(sc)] * 3
            ec = [rgb_to_luminosity(ec)] * 3
            use_hue = False
        apply_gradient_from_t(
            context, mesh, vcol, vert_t, sc, ec,
            use_hue_blend=use_hue, use_ramp=use_ramp,
            perceptual_blend=(self.blend_space == 'PERCEPTUAL'),
            apply_alpha=self.apply_alpha, bias=self.bias, respect_face_mask=True,
        )
        return {'FINISHED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, "mode", text="")
        if self.mode in {'AXIS', 'CYLINDRICAL', 'RADIAL'}:
            row = col.row(align=True)
            row.prop(self, "axis", expand=True)
            row.prop(self, "space", expand=True)
            if self.mode == 'CYLINDRICAL':
                col.prop(self, "angle_offset", slider=True)
        elif self.mode == 'DIRECTIONAL':
            row = col.row(align=True)
            row.prop(self, "space", expand=True)
            col.prop(self, "light_dir", text="")
        elif self.mode == 'RIM':
            col.prop(self, "power", slider=True)
        elif self.mode == 'BOUNDARY':
            row = col.row(align=True)
            row.prop(self, "boundary_source", expand=True)
            row = col.row(align=True)
            row.prop(self, "max_dist", slider=True)
            row.prop(self, "smooth", slider=True)
        col.prop(self, "bias", slider=True)
        _draw_gradient_colors(col, self)


class VERTEXCOLORMASTER_OT_Polyline3DGradient(bpy.types.Operator):
    """Click 3D vertices/edges/faces (orbit freely between clicks) to paint a 3D polyline gradient"""
    bl_idname = 'paint.vcm_polyline_3d_gradient'
    bl_label = 'VCM Polyline 3D Gradient'
    bl_options = {'REGISTER', 'UNDO'}

    _handle = None
    line_shader = None
    circle_shader = None

    mode: EnumProperty(
        name="Mode",
        items=(
            ('ALONG', "Along Path", "Gradient runs from start to end of the 3D polyline"),
            ('RIBBON', "Ribbon / Outward", "Gradient radiates outward in 3D from the polyline"),
        ),
        default='ALONG',
    )
    width: FloatProperty(
        name="Width",
        default=0.0,
        min=0.0,
        soft_max=5.0,
        description="World-space ribbon radius (0 = 25% of polyline length)"
    )
    start_color: FloatVectorProperty(name="Start Color", subtype='COLOR', default=[1.0, 0.0, 0.0], min=0.0, max=1.0)
    end_color: FloatVectorProperty(name="End Color", subtype='COLOR', default=[0.0, 1.0, 0.0], min=0.0, max=1.0)
    use_hue_blend: BoolProperty(name="Use Hue Blend", default=False)
    blend_space: EnumProperty(name="Space", items=blend_space_items, default='LINEAR')
    apply_alpha: BoolProperty(name="Apply Alpha", default=False)
    flip_colors: BoolProperty(name="Flip", default=False, options={'SKIP_SAVE'}, update=_flip_gradient_colors)
    bias: FloatProperty(name="Bias", default=0.0, min=-1.0, max=1.0, precision=3, step=1, options={'SKIP_SAVE'})
    use_ramp: BoolProperty(default=False, options={'HIDDEN'})
    points_3d: CollectionProperty(type=VCM_Point3D)
    ramp_color_mode: EnumProperty(name="Color Mode", items=[('RGB', "RGB", ""), ('HSV', "HSV", ""), ('HSL', "HSL", "")], default='RGB')
    ramp_hue_interpolation: EnumProperty(name="Hue", items=[('NEAR', "Near", ""), ('FAR', "Far", ""), ('CW', "CW", ""), ('CCW', "CCW", "")], default='NEAR')
    ramp_interpolation: EnumProperty(name="Interpolation", items=[('EASE', "Ease", ""), ('CARDINAL', "Cardinal", ""), ('LINEAR', "Linear", ""), ('B_SPLINE', "B-Spline", ""), ('CONSTANT', "Constant", "")], default='LINEAR')
    ramp_count: IntProperty(default=2, min=2, max=32, name="Stops")
    ramp_stops: CollectionProperty(type=VCM_RampStop)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def cancel(self, context):
        _cleanup_modal_overlay(self, context)

    def _refresh_status(self, context, free_surface):
        npts = len(self._pts_local)
        items = [
            ("Polyline 3D ({0})".format(npts), None),
            ("Pick Point", 'MOUSE_LMB'),
            ("Apply", 'EVENT_RETURN' if bpy.app.version >= (4, 3, 0) else None) if npts >= 2 else ("Need 2+ pts", None),
            ("Orbit", 'MOUSE_MMB'),
            ("Free Surface: " + ("ON" if free_surface else "OFF"), 'EVENT_CTRL'),
            ("Undo Pt", 'EVENT_BACKSPACE' if bpy.app.version >= (4, 3, 0) else None),
            ("Cancel", 'EVENT_ESC'),
        ]
        hint = "Polyline 3D ({0}) | LMB: Pick | MMB: Orbit | Enter/RMB: Apply | Backspace: Undo | Ctrl: Free Surface | Esc: Cancel".format(npts)
        _set_modal_status(self, context, (npts, free_surface), hint, items)

    def invoke(self, context, event):
        if context.area.type != 'VIEW_3D':
            return {'CANCELLED'}
        brush = get_paint_color_source(context)
        if brush is None:
            return {'CANCELLED'}
        settings = context.scene.vertex_color_master_settings
        self.bias = 0.0
        self.flip_colors = False
        self.start_color = brush.color
        self.end_color = brush.secondary_color
        is_iso = get_isolated_channel_ids(get_active_vcol(context.active_object.data)) is not None
        self.use_ramp = (not is_iso) and (settings.brush_color_mode == 'RAMP')
        self._pts_local = []
        if self.line_shader is None:
            type(self).line_shader = get_shader_builtin('SMOOTH_COLOR')
        if self.circle_shader is None:
            type(self).circle_shader = get_shader_builtin('UNIFORM_COLOR')
        self.line_params = {"colors": [brush.color[:] + (1.0,), brush.secondary_color[:] + (1.0,)], "poly3d_coords": []}
        if self.use_ramp:
            rn = get_vcm_color_ramp_node(context, create=False)
            if rn:
                self.line_params["ramp_colors"] = _eval_ramp_samples(rn.color_ramp, 32, perceptual=(self.blend_space == 'PERCEPTUAL'))
        args = (self, context, self.line_params, self.line_shader, self.circle_shader)
        self._handle = bpy.types.SpaceView3D.draw_handler_add(draw_gradient_callback, args, 'WINDOW', 'POST_PIXEL')
        self._status_key = None
        self._cursor_set = False
        if getattr(context, "window", None):
            context.window.cursor_modal_set('CROSSHAIR')
            self._cursor_set = True
        self._refresh_status(context, False)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        self.cancel(context)
        self.points_3d.clear()
        for p in self._pts_local:
            item = self.points_3d.add()
            item.x, item.y, item.z = p.x, p.y, p.z
        if self.use_ramp:
            _load_ramp_into_op(context, self)
        return self.execute(context)

    def modal(self, context, event):
        context.area.tag_redraw()
        free_surface = bool(event.ctrl)
        local_co, pos2d = _pick_surface_point(context, event, snap_to_targets=not free_surface)
        if pos2d is not None:
            self.line_params["snap_pos"] = pos2d
        else:
            self.line_params.pop("snap_pos", None)
        self.line_params["poly3d_coords"] = self._pts_local + ([local_co] if local_co is not None else [])
        self._refresh_status(context, free_surface)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and local_co is not None:
            if len(self._pts_local) < 32 and (not self._pts_local or (local_co - self._pts_local[-1]).length_squared > 1e-10):
                self._pts_local.append(local_co.copy())
        elif event.type == 'BACK_SPACE' and event.value == 'PRESS' and self._pts_local:
            self._pts_local.pop()
        elif event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if len(self._pts_local) >= 2:
                return self._finish(context)
        elif event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            if len(self._pts_local) >= 2:
                return self._finish(context)
            self.cancel(context)
            return {'CANCELLED'}
        elif event.type == 'ESC':
            self.cancel(context)
            return {'CANCELLED'}
        elif event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if len(self.points_3d) < 2:
            return {'CANCELLED'}
        obj = context.active_object
        mesh = obj.data
        vcol = get_or_create_vcol(mesh)
        isolate = get_isolated_channel_ids(vcol)
        use_ramp = self.use_ramp and (isolate is None)
        if use_ramp:
            _write_op_into_ramp(context, self)
            endpoints = read_ramp_endpoints(context)
            brush = get_paint_color_source(context)
            if endpoints is not None and brush is not None:
                brush.color, brush.secondary_color = endpoints
            reset_ramp_sync_state(context)

        mw = obj.matrix_world
        vert_mask = mesh.use_paint_mask_vertex
        pts_w = []
        vis = []
        for vi, v in enumerate(mesh.vertices):
            if vert_mask and not v.select:
                continue
            pts_w.append(mw @ v.co)
            vis.append(vi)
        poly_w = [mw @ Vector((p.x, p.y, p.z)) for p in self.points_3d]
        proj_t = project_points_to_polyline_t(pts_w, poly_w, mode=self.mode, width=self.width)
        vert_t = {vis[i]: t for i, t in proj_t.items()}

        sc = list(self.start_color)
        ec = list(self.end_color)
        use_hue = self.use_hue_blend
        if isolate is not None:
            sc = [rgb_to_luminosity(sc)] * 3
            ec = [rgb_to_luminosity(ec)] * 3
            use_hue = False
        apply_gradient_from_t(
            context, mesh, vcol, vert_t, sc, ec,
            use_hue_blend=use_hue, use_ramp=use_ramp,
            perceptual_blend=(self.blend_space == 'PERCEPTUAL'),
            apply_alpha=self.apply_alpha, bias=self.bias, respect_face_mask=True,
        )
        return {'FINISHED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "mode", expand=True)
        if self.mode == 'RIBBON':
            col.prop(self, "width", slider=True)
        col.prop(self, "bias", slider=True)
        _draw_gradient_colors(col, self)


# =============================================================================
# Real-time Color Adjustment Operators
# =============================================================================

def store_vcol_colors(mesh, vcol):
    """Store all vertex colors for later restoration."""
    count = len(vcol.data) * 4
    if count == 0:
        return None
    buf = array('f', [0.0]) * count
    vcol.data.foreach_get('color', buf)
    return buf


def restore_vcol_colors(mesh, vcol, colors):
    """Restore vertex colors from stored data."""
    if colors is None or len(colors) != len(vcol.data) * 4:
        return
    vcol.data.foreach_set('color', colors)
    mesh.update()


class VERTEXCOLORMASTER_OT_AdjustHSV(bpy.types.Operator):
    """Adjust Hue, Saturation, and Value of vertex colors (real-time preview)"""
    bl_idname = 'paint.vcm_adjust_hsv'
    bl_label = 'VCM Adjust HSV'
    bl_options = {'REGISTER', 'UNDO'}

    hue: FloatProperty(
        name="Hue",
        description="Hue value (0.5 = no change)",
        default=0.5,
        min=0.0,
        max=1.0,
        precision=3,
        step=1
    )

    saturation: FloatProperty(
        name="Saturation",
        description="Saturation multiplier (1.0 = no change)",
        default=1.0,
        min=0.0,
        max=2.0,
        precision=3,
        step=1
    )

    value: FloatProperty(
        name="Value",
        description="Value/Brightness multiplier (1.0 = no change)",
        default=1.0,
        min=0.0,
        max=2.0,
        precision=3,
        step=1
    )

    colorize: BoolProperty(
        name="Colorize",
        description="Apply single hue to all colors (tinting effect, like sepia)",
        default=False
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect",
        default={'R', 'G', 'B'},
    )

    keep_values: BoolProperty(
        name="Keep Values",
        description="Remember these values for next use",
        default=False
    )

    isolate_mode: BoolProperty(default=False)

    # Class-level storage for keeping values between uses
    _last_hue = 0.5
    _last_saturation = 1.0
    _last_value = 1.0
    _last_colorize = False
    _last_keep_values = False

    # Internal storage
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        settings = context.scene.vertex_color_master_settings
        
        # Store original colors for real-time preview
        self._original_colors = store_vcol_colors(mesh, vcol)
        
        # Check isolate mode
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        # Use last values if keep_values was enabled, otherwise reset to defaults
        if VERTEXCOLORMASTER_OT_AdjustHSV._last_keep_values:
            self.hue = VERTEXCOLORMASTER_OT_AdjustHSV._last_hue
            self.saturation = VERTEXCOLORMASTER_OT_AdjustHSV._last_saturation
            self.value = VERTEXCOLORMASTER_OT_AdjustHSV._last_value
            self.colorize = VERTEXCOLORMASTER_OT_AdjustHSV._last_colorize
            self.keep_values = True
        else:
            self.hue = 0.5
            self.saturation = 1.0
            self.value = 1.0
            self.colorize = False
            self.keep_values = False
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        # Restore original colors first, then apply new adjustment
        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)
        
        # Save values if keep_values is enabled
        if self.keep_values:
            VERTEXCOLORMASTER_OT_AdjustHSV._last_hue = self.hue
            VERTEXCOLORMASTER_OT_AdjustHSV._last_saturation = self.saturation
            VERTEXCOLORMASTER_OT_AdjustHSV._last_value = self.value
            VERTEXCOLORMASTER_OT_AdjustHSV._last_colorize = self.colorize
        VERTEXCOLORMASTER_OT_AdjustHSV._last_keep_values = self.keep_values
        
        h_offset = self.hue - 0.5
        
        adjust_hsv(mesh, vcol, h_offset, self.saturation, self.value, self.colorize, self.active_channels)
        
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "hue", slider=True)
        col.prop(self, "saturation", slider=True)
        col.prop(self, "value", slider=True)
        col.prop(self, "colorize")
        
        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)
        col.prop(self, "keep_values")


class VERTEXCOLORMASTER_OT_ColorBalance(bpy.types.Operator):
    """Adjust color balance in shadows, midtones, and highlights (real-time preview)"""
    bl_idname = 'paint.vcm_color_balance'
    bl_label = 'VCM Color Balance'
    bl_options = {'REGISTER', 'UNDO'}

    # Shadows (-100 to +100)
    shadows_r: FloatProperty(
        name="Cyan-Red",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    shadows_g: FloatProperty(
        name="Magenta-Green",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    shadows_b: FloatProperty(
        name="Yellow-Blue",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )

    # Midtones (-100 to +100)
    midtones_r: FloatProperty(
        name="Cyan-Red",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    midtones_g: FloatProperty(
        name="Magenta-Green",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    midtones_b: FloatProperty(
        name="Yellow-Blue",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )

    # Highlights (-100 to +100)
    highlights_r: FloatProperty(
        name="Cyan-Red",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    highlights_g: FloatProperty(
        name="Magenta-Green",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )
    highlights_b: FloatProperty(
        name="Yellow-Blue",
        default=0.0,
        min=-100.0,
        max=100.0,
        precision=1,
        step=100
    )

    blend_space: EnumProperty(
        name="Space",
        items=blend_space_items,
        default='LINEAR',
        description="Linear: raw values (masks/shaders). Perceptual: sRGB, visual 50% gray (like Photoshop)"
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)

    # Internal storage
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        # Store original colors
        self._original_colors = store_vcol_colors(mesh, vcol)
        
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        # Reset to defaults
        self.shadows_r = self.shadows_g = self.shadows_b = 0.0
        self.midtones_r = self.midtones_g = self.midtones_b = 0.0
        self.highlights_r = self.highlights_g = self.highlights_b = 0.0
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        # Restore original colors first
        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        # Convert from -100 to +100 to -1 to +1
        shadows = [self.shadows_r / 100.0, self.shadows_g / 100.0, self.shadows_b / 100.0]
        midtones = [self.midtones_r / 100.0, self.midtones_g / 100.0, self.midtones_b / 100.0]
        highlights = [self.highlights_r / 100.0, self.highlights_g / 100.0, self.highlights_b / 100.0]

        color_balance_selected(mesh, vcol, shadows, midtones, highlights, self.active_channels,
                               perceptual=(self.blend_space == 'PERCEPTUAL'))

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        for label, prefix in (("Shadows", "shadows"), ("Midtones", "midtones"), ("Highlights", "highlights")):
            split = col.split(factor=0.28, align=True)
            split.label(text=label)
            row = split.row(align=True)
            row.prop(self, f"{prefix}_r", text="R", slider=True)
            row.prop(self, f"{prefix}_g", text="G", slider=True)
            row.prop(self, f"{prefix}_b", text="B", slider=True)

        row = col.row(align=True)
        row.prop(self, "blend_space", expand=True)

        if not self.isolate_mode:
            row = col.row()
            row.label(text="Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Exposure(bpy.types.Operator):
    """Adjust exposure and gamma of vertex colors (real-time preview)"""
    bl_idname = 'paint.vcm_exposure'
    bl_label = 'VCM Exposure'
    bl_options = {'REGISTER', 'UNDO'}

    exposure: FloatProperty(
        name="Exposure",
        description="Exposure adjustment in stops",
        default=0.0,
        min=-5.0,
        max=5.0,
        soft_min=-2.0,
        soft_max=2.0,
        precision=3,
        step=1
    )

    gamma: FloatProperty(
        name="Gamma",
        description="Gamma correction (1.0 = no change)",
        default=1.0,
        min=0.1,
        max=10.0,
        soft_min=0.5,
        soft_max=2.0,
        precision=3,
        step=1
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)

    # Internal storage
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        # Store original colors
        self._original_colors = store_vcol_colors(mesh, vcol)
        
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        # Reset to defaults
        self.exposure = 0.0
        self.gamma = 1.0
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        # Restore original colors first
        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        adjust_exposure_selected(mesh, vcol, self.exposure, self.gamma, self.active_channels)

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        row = col.row(align=True)
        row.prop(self, "exposure", slider=True)
        row.prop(self, "gamma", slider=True)

        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Contrast(bpy.types.Operator):
    """Adjust contrast of vertex colors (real-time preview)"""
    bl_idname = 'paint.vcm_contrast'
    bl_label = 'VCM Contrast'
    bl_options = {'REGISTER', 'UNDO'}

    contrast: FloatProperty(
        name="Contrast",
        description="Contrast multiplier (1.0 = no change)",
        default=1.0,
        min=0.0,
        max=3.0,
        soft_min=0.5,
        soft_max=2.0,
        precision=3,
        step=1
    )

    blend_space: EnumProperty(
        name="Space",
        items=blend_space_items,
        default='LINEAR',
        description="Linear: raw values (masks/shaders). Perceptual: sRGB, visual 50% gray (like Photoshop)"
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        self._original_colors = store_vcol_colors(mesh, vcol)
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        self.contrast = 1.0
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        adjust_contrast_selected(mesh, vcol, self.contrast, self.active_channels,
                                 perceptual=(self.blend_space == 'PERCEPTUAL'))

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "contrast", slider=True)
        row = col.row(align=True)
        row.prop(self, "blend_space", expand=True)

        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Vibrance(bpy.types.Operator):
    """Adjust vibrance of vertex colors - smart saturation (real-time preview)"""
    bl_idname = 'paint.vcm_vibrance'
    bl_label = 'VCM Vibrance'
    bl_options = {'REGISTER', 'UNDO'}

    vibrance: FloatProperty(
        name="Vibrance",
        description="Vibrance adjustment (affects less saturated colors more)",
        default=0.0,
        min=-1.0,
        max=1.0,
        precision=3,
        step=1
    )

    blend_space: EnumProperty(
        name="Space",
        items=blend_space_items,
        default='LINEAR',
        description="Linear: raw values (masks/shaders). Perceptual: sRGB, visual 50% gray (like Photoshop)"
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        self._original_colors = store_vcol_colors(mesh, vcol)
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        self.vibrance = 0.0
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        adjust_vibrance_selected(mesh, vcol, self.vibrance, self.active_channels,
                                 perceptual=(self.blend_space == 'PERCEPTUAL'))

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "vibrance", slider=True)
        row = col.row(align=True)
        row.prop(self, "blend_space", expand=True)

        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_Levels(bpy.types.Operator):
    """Adjust levels of vertex colors - Photoshop-style (real-time preview)"""
    bl_idname = 'paint.vcm_levels'
    bl_label = 'VCM Levels'
    bl_options = {'REGISTER', 'UNDO'}

    in_black: FloatProperty(
        name="Input Black",
        description="Input black point",
        default=0.0,
        min=0.0,
        max=1.0
    )

    in_white: FloatProperty(
        name="Input White",
        description="Input white point",
        default=1.0,
        min=0.0,
        max=1.0
    )

    gamma: FloatProperty(
        name="Gamma",
        description="Midtone gamma (1.0 = no change)",
        default=1.0,
        min=0.1,
        max=9.99,
        soft_min=0.5,
        soft_max=2.0,
        precision=3,
        step=1
    )

    out_black: FloatProperty(
        name="Output Black",
        description="Output black point",
        default=0.0,
        min=0.0,
        max=1.0,
        precision=3,
        step=1
    )

    out_white: FloatProperty(
        name="Output White",
        description="Output white point",
        default=1.0,
        min=0.0,
        max=1.0,
        precision=3,
        step=1
    )

    blend_space: EnumProperty(
        name="Space",
        items=blend_space_items,
        default='LINEAR',
        description="Linear: raw values (masks/shaders). Perceptual: sRGB, visual 50% gray (like Photoshop)"
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        self._original_colors = store_vcol_colors(mesh, vcol)
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        # Reset to defaults
        self.in_black = 0.0
        self.in_white = 1.0
        self.gamma = 1.0
        self.out_black = 0.0
        self.out_white = 1.0
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        adjust_levels_selected(mesh, vcol, self.in_black, self.in_white,
                               self.out_black, self.out_white, self.gamma,
                               self.active_channels,
                               perceptual=(self.blend_space == 'PERCEPTUAL'))

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)

        split = col.split(factor=0.2, align=True)
        split.label(text="In")
        row = split.row(align=True)
        row.prop(self, "in_black", text="Blk", slider=True)
        row.prop(self, "in_white", text="Wht", slider=True)
        col.prop(self, "gamma", slider=True)

        split = col.split(factor=0.2, align=True)
        split.label(text="Out")
        row = split.row(align=True)
        row.prop(self, "out_black", text="Blk", slider=True)
        row.prop(self, "out_white", text="Wht", slider=True)

        row = col.row(align=True)
        row.prop(self, "blend_space", expand=True)

        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)


class VERTEXCOLORMASTER_OT_LiveFill(bpy.types.Operator):
    """Fill vertex colors with a specific color (real-time preview)"""
    bl_idname = 'paint.vcm_live_fill'
    bl_label = 'VCM Live Fill'
    bl_options = {'REGISTER', 'UNDO'}

    color: FloatVectorProperty(
        name="Fill Color",
        subtype='COLOR',
        default=[1.0, 1.0, 1.0],
        description="Color to fill with."
    )

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to affect.",
        default={'R', 'G', 'B'},
    )

    isolate_mode: BoolProperty(default=False)
    _original_colors = None

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def invoke(self, context, event):
        settings = context.scene.vertex_color_master_settings
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)
        
        self._original_colors = store_vcol_colors(mesh, vcol)
        self.isolate_mode = get_isolated_channel_ids(vcol) is not None
        self.active_channels = settings.active_channels if not self.isolate_mode else {'R', 'G', 'B'}
        
        # Initialize with current brush color
        brush = get_paint_color_source(context)
        if brush:
             self.color = [brush.color[0], brush.color[1], brush.color[2]]
        
        return self.execute(context)

    def execute(self, context):
        mesh = context.active_object.data
        vcol = get_or_create_vcol(mesh)

        if self._original_colors:
            restore_vcol_colors(mesh, vcol, self._original_colors)

        fill_selected_color(mesh, vcol, self.color, self.active_channels)

        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.prop(self, "color")

        if not self.isolate_mode:
            col.separator()
            row = col.row()
            row.label(text="Active Channels:")
            row.prop(self, "active_channels", expand=True)


# This also supports value flipping, but otherwise can be# replaced in UI with paint.brush_colors_flip
class VERTEXCOLORMASTER_OT_FlipBrushColors(bpy.types.Operator):
    """Toggle foreground and background brush colors"""
    bl_idname = 'paint.vcm_brush_colors_flip'
    bl_label = "VCM Flip Brush Colors"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.mode == 'VERTEX_PAINT' and obj.type == 'MESH'

    def execute(self, context):
        brush = get_paint_color_source(context)
        if brush is None:
            return {'CANCELLED'}
        settings = context.scene.vertex_color_master_settings

        obj = context.active_object
        is_isolated = (
            obj is not None
            and obj.type == 'MESH'
            and obj.mode == 'VERTEX_PAINT'
            and get_isolated_channel_ids(get_active_vcol(obj.data)) is not None
        )
        if is_isolated:
            v1 = settings.brush_value_isolate
            v2 = settings.brush_secondary_value_isolate
            settings.brush_value_isolate = v2
            settings.brush_secondary_value_isolate = v1
            brush.color = Color((v2, v2, v2))
            brush.secondary_color = Color((v1, v1, v1))
        elif settings.brush_color_mode == 'RAMP':
            ramp_node = get_vcm_color_ramp_node(context, create=False)
            if ramp_node and len(ramp_node.color_ramp.elements) >= 2:
                elements = ramp_node.color_ramp.elements
                flipped = sorted(((1.0 - e.position, tuple(e.color)) for e in elements), key=lambda s: s[0])
                _set_ramp_stops(ramp_node, flipped)
                endpoints = read_ramp_endpoints(context)
                if endpoints is not None:
                    brush.color, brush.secondary_color = endpoints
                reset_ramp_sync_state(context)
            else:
                color = Color(brush.color)
                brush.color = brush.secondary_color
                brush.secondary_color = color
        else:
            color = Color(brush.color)
            brush.color = brush.secondary_color
            brush.secondary_color = color
            sync_colors_to_ramp(context, brush.color, brush.secondary_color, create=False)

        return {'FINISHED'}




