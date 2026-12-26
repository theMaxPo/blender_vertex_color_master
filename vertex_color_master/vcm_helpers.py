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
import bmesh
import random
from math import fmod, pi, sqrt, cos, sin, atan2, hypot, radians
import heapq
from mathutils import Color, Vector
from .vcm_globals import *
from .vcm_compat import (
    BLENDER_4_1,
    BLENDER_5_0,
    USE_COLOR_ATTRIBUTES,
    get_active_vcol,
    get_or_create_vcol,
    get_paint_color_source,
    get_vertex_colors,
    get_vcol_by_name,
    has_vertex_colors,
    set_auto_smooth,
    get_bmesh_color_layer,
)


def is_point_domain(vcol):
    return USE_COLOR_ATTRIBUTES and getattr(vcol, 'domain', 'CORNER') == 'POINT'


def get_target_color_indices(mesh, vcol):
    """Return indices into vcol.data respecting both domain (POINT/CORNER) and paint masks."""
    if is_point_domain(vcol):
        if mesh.use_paint_mask:
            return {vi for poly in mesh.polygons if poly.select for vi in poly.vertices}
        if mesh.use_paint_mask_vertex:
            return [i for i, v in enumerate(mesh.vertices) if v.select]
        return range(len(mesh.vertices))
    if mesh.use_paint_mask:
        return [li for poly in mesh.polygons if poly.select for li in poly.loop_indices]
    if mesh.use_paint_mask_vertex:
        verts = mesh.vertices
        return [li for li, loop in enumerate(mesh.loops) if verts[loop.vertex_index].select]
    return range(len(mesh.loops))

def posterize(value, steps):
    return round(value * steps) / steps


def remap(value, min0, max0, min1, max1):
    r0 = max0 - min0
    if r0 == 0:
        return min1
    r1 = max1 - min1
    return ((value - min0) * r1) / r0 + min1


def channel_id_to_idx(id):
    if id == red_id:
        return 0
    if id == green_id:
        return 1
    if id == blue_id:
        return 2
    if id == alpha_id:
        return 3
    # default to red
    return 0


def get_active_channel_mask(active_channels):
    rgba_mask = [True if cid in active_channels else False for cid in valid_channel_ids]
    return rgba_mask


def get_isolated_channel_ids(vcol):
    if vcol is None:
        return None
    vcol_id = vcol.name
    prefix = isolate_mode_name_prefix
    prefix_len = len(prefix)

    if (vcol_id.startswith(prefix + '_')
            and len(vcol_id) > prefix_len + 3
            and vcol_id[prefix_len + 2] == '_'):
        iso_vcol_id = vcol_id[prefix_len + 3:]
        iso_channel_id = vcol_id[prefix_len + 1]
        if iso_channel_id in valid_channel_ids:
            return [iso_vcol_id, iso_channel_id]

    return None


def rgb_to_luminosity(color):
    # Y = 0.299 R + 0.587 G + 0.114 B
    return color[0] * 0.299 + color[1] * 0.587 + color[2] * 0.114


def _srgb_channel_to_linear(c):
    return c / 12.92 if c <= 0.04045 else pow((c + 0.055) / 1.055, 2.4)


def _linear_channel_to_srgb(c):
    return c * 12.92 if c <= 0.0031308 else 1.055 * pow(c, 1.0 / 2.4) - 0.055


def srgb_to_linear(color):
    """
    Convert a color from sRGB to Linear space using accurate formula.
    """
    color.r = _srgb_channel_to_linear(color.r)
    color.g = _srgb_channel_to_linear(color.g)
    color.b = _srgb_channel_to_linear(color.b)
    return color


def linear_to_srgb(color):
    """
    Convert a color from Linear to sRGB space using accurate formula.
    """
    color.r = _linear_channel_to_srgb(color.r)
    color.g = _linear_channel_to_srgb(color.g)
    color.b = _linear_channel_to_srgb(color.b)
    return color


def convert_rgb_to_luminosity(mesh, src_vcol, dst_vcol, dst_channel_idx, dst_all_channels=False):
    if len(src_vcol.data) != len(dst_vcol.data):
        return False
    count = len(dst_vcol.data)
    if dst_all_channels:
        for idx in range(count):
            luminosity = rgb_to_luminosity(src_vcol.data[idx].color)
            c = list(dst_vcol.data[idx].color)
            c[0] = luminosity # assigning this way will preserve dst alpha
            c[1] = luminosity
            c[2] = luminosity
            dst_vcol.data[idx].color = c
    else:
        for idx in range(count):
            luminosity = rgb_to_luminosity(src_vcol.data[idx].color)
            dst_vcol.data[idx].color[dst_channel_idx] = luminosity
    mesh.update()
    return True


# alpha_mode
# 'OVERWRITE' - replace with copied channel value
# 'PRESERVE' - keep existing alpha value
# 'FILL' - fill alpha with 1.0
def copy_channel(mesh, src_vcol, dst_vcol, src_channel_idx, dst_channel_idx, swap=False,
                 dst_all_channels=False, alpha_mode='PRESERVE'):
    if len(src_vcol.data) != len(dst_vcol.data):
        return False
    count = len(dst_vcol.data)
    if dst_all_channels:
        color_size = len(src_vcol.data[0].color) if count > 0 else 3
        if alpha_mode == 'OVERWRITE' or color_size < 4:
            for idx in range(count):
                src_val = src_vcol.data[idx].color[src_channel_idx]
                dst_vcol.data[idx].color = [src_val] * color_size
        elif alpha_mode == 'FILL':
            for idx in range(count):
                src_val = src_vcol.data[idx].color[src_channel_idx]
                dst_vcol.data[idx].color = [src_val, src_val, src_val, 1.0]
        else: # default to preserve
            for idx in range(count):
                src_val = src_vcol.data[idx].color[src_channel_idx]
                c = list(dst_vcol.data[idx].color)
                c[0] = src_val
                c[1] = src_val
                c[2] = src_val
                dst_vcol.data[idx].color = c
    else:
        if swap:
            for idx in range(count):
                src_val = src_vcol.data[idx].color[src_channel_idx]
                dst_val = dst_vcol.data[idx].color[dst_channel_idx]
                dst_vcol.data[idx].color[dst_channel_idx] = src_val
                src_vcol.data[idx].color[src_channel_idx] = dst_val
        else:
            for idx in range(count):
                dst_vcol.data[idx].color[dst_channel_idx] = src_vcol.data[idx].color[src_channel_idx]

    mesh.update()
    return True


def blend_channels(mesh, src_vcol, dst_vcol, src_channel_idx, dst_channel_idx, result_channel_idx, operation='ADD'):
    if len(src_vcol.data) != len(dst_vcol.data):
        return False
    count = len(dst_vcol.data)
    if operation == 'ADD':
        for idx in range(count):
            val = src_vcol.data[idx].color[src_channel_idx] + dst_vcol.data[idx].color[dst_channel_idx]
            dst_vcol.data[idx].color[result_channel_idx] = max(0.0, min(val, 1.0))  # clamp
    elif operation == 'SUB':
        for idx in range(count):
            val = src_vcol.data[idx].color[src_channel_idx] - dst_vcol.data[idx].color[dst_channel_idx]
            dst_vcol.data[idx].color[result_channel_idx] = max(0.0, min(val, 1.0))  # clamp
    elif operation == 'MUL':
        for idx in range(count):
            val = src_vcol.data[idx].color[src_channel_idx] * dst_vcol.data[idx].color[dst_channel_idx]
            dst_vcol.data[idx].color[result_channel_idx] = val
    elif operation == 'DIV':
        for idx in range(count):
            src = src_vcol.data[idx].color[src_channel_idx]
            dst = dst_vcol.data[idx].color[dst_channel_idx]
            val = 0.0 if src == 0.0 else 1.0 if dst == 0.0 else src / dst
            dst_vcol.data[idx].color[result_channel_idx] = max(0.0, min(val, 1.0))  # clamp
    elif operation == 'LIGHTEN':
        for idx in range(count):
            src = src_vcol.data[idx].color[src_channel_idx]
            dst = dst_vcol.data[idx].color[dst_channel_idx]
            dst_vcol.data[idx].color[result_channel_idx] = src if src > dst else dst
    elif operation == 'DARKEN':
        for idx in range(count):
            src = src_vcol.data[idx].color[src_channel_idx]
            dst = dst_vcol.data[idx].color[dst_channel_idx]
            dst_vcol.data[idx].color[result_channel_idx] = src if src < dst else dst
    elif operation == 'MIX':
        for idx in range(count):
            dst_vcol.data[idx].color[result_channel_idx] = src_vcol.data[idx].color[src_channel_idx]
    else:
        return False

    mesh.update()
    return True


def uvs_to_color(mesh, src_uv, dst_vcol, dst_u_idx=0, dst_v_idx=1):
    # by default copy u->r and v->g
    # uv range is -inf, inf so use fmod to remap to 0-1
    for loop_index, loop in enumerate(mesh.loops):
        c = dst_vcol.data[loop_index].color
        uv = src_uv.data[loop_index].uv
        u = fmod(uv[0], 1.0)
        v = fmod(uv[1], 1.0)
        c[dst_u_idx] = u + 1.0 if u < 0 else u
        c[dst_v_idx] = v + 1.0 if v < 0 else v
        dst_vcol.data[loop_index].color = c

    mesh.update()


def color_to_uvs(mesh, src_vcol, dst_uv, src_u_idx=0, src_v_idx=1):
    # by default copy r->u and g->v
    for loop_index, loop in enumerate(mesh.loops):
        c = src_vcol.data[loop_index].color
        uv = [c[src_u_idx], c[src_v_idx]]
        dst_uv.data[loop_index].uv = uv

    mesh.update()


def get_custom_normals(obj):
    if BLENDER_4_1:
        return [n.vector.copy() for n in obj.data.corner_normals]
    # Not entirely sure why this works and [loop.normal for loop in obj.data.loops] doesn't work...
    # note that these normals are in world space... seems to be a huge pain to get tangent space normals
    obj.data.calc_normals_split()
    return [loop.normal.copy() for loop in obj.data.loops]


def normals_to_color(mesh, normals, dst_vcol):
    # copy normal xyz to color rgb
    for loop_index, loop in enumerate(mesh.loops):
        c = dst_vcol.data[loop_index].color
        n = normals[loop_index]
        # remap to values that can be displayed
        c[0] = remap(n[0], -1.0, 1.0, 0.0, 1.0)
        c[1] = remap(n[1], -1.0, 1.0, 0.0, 1.0)
        c[2] = remap(n[2], -1.0, 1.0, 0.0, 1.0)
        dst_vcol.data[loop_index].color = c

    mesh.update()


def color_to_normals(mesh, src_vcol):
    # ensure the mesh has empty split normals
    if not BLENDER_4_1 and not mesh.has_custom_normals:
        mesh.create_normals_split()
        set_auto_smooth(mesh, True)

    # create a structure that matches the required input of the normals_split_custom_set function
    clnors = [Vector()] * len(mesh.loops)

    for loop_index, loop in enumerate(mesh.loops):
        c = src_vcol.data[loop_index].color
        # remap color to normal range
        n = Vector([remap(channel, 0.0, 1.0, -1.0, 1.0) for channel in c[0:3]])
        if n.length_squared == 0.0:
            n = mesh.corner_normals[loop_index].vector.copy() if BLENDER_4_1 else Vector((0.0, 0.0, 1.0))
            if n.length_squared == 0.0:
                n = Vector((0.0, 0.0, 1.0))
        else:
            n.normalize()
        clnors[loop_index] = n   

    mesh.normals_split_custom_set(clnors)   
    mesh.update()  


def weights_to_color(mesh, src_vgroup_idx, dst_vcol, dst_channel_idx, all_channels=False):
    vertex_weights = [0.0] * len(mesh.vertices)

    # build list of weights for vertex indices
    for i, vert in enumerate(mesh.vertices):
        for group in vert.groups:
            if group.group == src_vgroup_idx:
                vertex_weights[i] = group.weight
                break

    if is_point_domain(dst_vcol):
        if not all_channels:
            for vi, weight in enumerate(vertex_weights):
                dst_vcol.data[vi].color[dst_channel_idx] = weight
        else:
            for vi, weight in enumerate(vertex_weights):
                c = list(dst_vcol.data[vi].color)
                c[0] = c[1] = c[2] = weight
                dst_vcol.data[vi].color = c
    elif not all_channels:
        for loop_index, loop in enumerate(mesh.loops):
            dst_vcol.data[loop_index].color[dst_channel_idx] = vertex_weights[loop.vertex_index]
    else:
        for loop_index, loop in enumerate(mesh.loops):
            weight = vertex_weights[loop.vertex_index]
            c = list(dst_vcol.data[loop_index].color)
            c[0] = c[1] = c[2] = weight
            dst_vcol.data[loop_index].color = c

    mesh.update()


def color_to_weights(obj, src_vcol, src_channel_idx, dst_vgroup_idx):
    mesh = obj.data
    group = obj.vertex_groups[dst_vgroup_idx]
    mode = 'REPLACE'

    if is_point_domain(src_vcol):
        for i in range(len(mesh.vertices)):
            group.add([i], src_vcol.data[i].color[src_channel_idx], mode)
        mesh.update()
        return

    # build 2d array containing sum of color channel value, number of values
    # used to calculate average for vertex when setting weights
    vertex_values = [[0.0, 0] for i in range(0, len(mesh.vertices))]

    for loop_index, loop in enumerate(mesh.loops):
        vi = loop.vertex_index
        vertex_values[vi][0] += src_vcol.data[loop_index].color[src_channel_idx]
        vertex_values[vi][1] += 1

    for i in range(0, len(mesh.vertices)):
        cnt = vertex_values[i][1]
        weight = 0.0 if cnt == 0.0 else vertex_values[i][0] / cnt
        group.add([i], weight, mode)

    mesh.update()


def fill_selected(mesh, vcol, color, active_channels):
    vcol_data = vcol.data
    r, g, b, a = (red_id in active_channels, green_id in active_channels,
                  blue_id in active_channels, alpha_id in active_channels)
    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        if r: c[0] = color[0]
        if g: c[1] = color[1]
        if b: c[2] = color[2]
        if a: c[3] = color[3]
        vcol_data[idx].color = c
    mesh.update()


def invert_selected(mesh, vcol, active_channels):
    vcol_data = vcol.data
    r, g, b, a = (red_id in active_channels, green_id in active_channels,
                  blue_id in active_channels, alpha_id in active_channels)
    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        if r: c[0] = 1 - c[0]
        if g: c[1] = 1 - c[1]
        if b: c[2] = 1 - c[2]
        if a: c[3] = 1 - c[3]
        vcol_data[idx].color = c
    mesh.update()


def posterize_selected(mesh, vcol, steps, active_channels):
    vcol_data = vcol.data
    r, g, b, a = (red_id in active_channels, green_id in active_channels,
                  blue_id in active_channels, alpha_id in active_channels)
    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        if r: c[0] = posterize(c[0], steps)
        if g: c[1] = posterize(c[1], steps)
        if b: c[2] = posterize(c[2], steps)
        if a: c[3] = posterize(c[3], steps)
        vcol_data[idx].color = c
    mesh.update()


def remap_selected(mesh, vcol, min0, max0, min1, max1, active_channels):
    vcol_data = vcol.data
    r, g, b, a = (red_id in active_channels, green_id in active_channels,
                  blue_id in active_channels, alpha_id in active_channels)
    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        if r: c[0] = remap(c[0], min0, max0, min1, max1)
        if g: c[1] = remap(c[1], min0, max0, min1, max1)
        if b: c[2] = remap(c[2], min0, max0, min1, max1)
        if a: c[3] = remap(c[3], min0, max0, min1, max1)
        vcol_data[idx].color = c
    mesh.update()


def adjust_hsv(mesh, vcol, h_offset, s_mult, v_mult, colorize, active_channels):
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]
    vcol_data = vcol.data

    for idx in get_target_color_indices(mesh, vcol):
        orig_color = vcol_data[idx].color
        c = Color(orig_color[:3])

        if colorize:
            h, s, v = c.hsv
            h = fmod(0.5 + h_offset, 1.0)
            s = max(0.0, min(0.5 * s_mult, 1.0)) if s == 0.0 else max(0.0, min(s * s_mult, 1.0))
            v = max(0.0, min(v * v_mult, 1.0))
            c.hsv = (h, s, v)
        else:
            if h_offset != 0.0:
                c.h = fmod(1.0 + c.h + h_offset, 1.0)
            if s_mult != 1.0:
                v_max = max(c.r, c.g, c.b)
                c.r = max(0.0, min(v_max + (c.r - v_max) * s_mult, 1.0))
                c.g = max(0.0, min(v_max + (c.g - v_max) * s_mult, 1.0))
                c.b = max(0.0, min(v_max + (c.b - v_max) * s_mult, 1.0))
            if v_mult != 1.0:
                c.r = max(0.0, min(c.r * v_mult, 1.0))
                c.g = max(0.0, min(c.g * v_mult, 1.0))
                c.b = max(0.0, min(c.b * v_mult, 1.0))

        new_color = list(orig_color)
        if channel_mask[0]: new_color[0] = c.r
        if channel_mask[1]: new_color[1] = c.g
        if channel_mask[2]: new_color[2] = c.b
        vcol_data[idx].color = new_color

    mesh.update()


# check isolate mode (shouldn't work in isolate mode...)
# set random seed in parent function
def set_island_colors_per_channel(mesh, rgba_mask, merge_similar, vmin, vmax):
    vcol = get_or_create_vcol(mesh)
    domain = vcol.domain if USE_COLOR_ATTRIBUTES else 'CORNER'
    is_point = domain == 'POINT'
    bpy.ops.object.mode_set(mode='EDIT', toggle=False)

    bm = bmesh.from_edit_mesh(mesh)
    bm.faces.ensure_lookup_table()
    color_layer = get_bmesh_color_layer(bm, vcol.name, domain)
    if color_layer is None:
        bpy.ops.object.mode_set(mode='VERTEX_PAINT', toggle=False)
        return False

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

    for index, island in enumerate(mesh_islands):
        rgba_values = []

        face_count = len(island)
        if merge_similar and face_count in island_colors.keys():
            rgba_values = island_colors[face_count]
        else:
            vrange = abs(vmax - vmin)
            rgba_values = [(vmin + random.random() * vrange) for i in range(4)]
            island_colors[face_count] = rgba_values

        if is_point:
            seen = set()
            for face in island:
                for vert in face.verts:
                    if vert in seen:
                        continue
                    seen.add(vert)
                    c = vert[color_layer]
                    vert[color_layer] = [v if rgba_mask[i] else c[i] for i, v in enumerate(rgba_values)]
        else:
            for face in island:
                for loop in face.loops:
                    c = loop[color_layer]
                    c = [v if rgba_mask[i] else c[i] for i, v in enumerate(rgba_values)]
                    loop[color_layer] = c

    # Restore selection
    for f in selected_faces:
        f.select = True

    bmesh.update_edit_mesh(mesh)
    bpy.ops.object.mode_set(mode='VERTEX_PAINT', toggle=False)
    return True


def get_layer_info(context):
    settings = context.scene.vertex_color_master_settings

    d = ' ' # delimiter
    s = settings.src_vcol_id
    src_type = s[:s.find(d)]
    src_id = s[s.find(d) + 1:]

    s = settings.dst_vcol_id
    dst_type = s[:s.find(d)]
    dst_id = s[s.find(d) + 1:]

    return [src_type, src_id, dst_type, dst_id]


def get_validated_input(context, get_src, get_dst):
    settings = context.scene.vertex_color_master_settings
    obj = context.active_object
    mesh = obj.data

    rv = {}
    message = None

    layer_info = get_layer_info(context)
    src_type = layer_info[0]
    src_id = layer_info[1]
    dst_type = layer_info[2]
    dst_id = layer_info[3]

    # are these conditions actually possible?
    if message is None:
        if (src_type == type_vcol or dst_type == type_vcol) and not has_vertex_colors(mesh):
            message = "Object has no vertex colors."
        if (src_type == type_vgroup or dst_type == type_vgroup) and obj.vertex_groups is None:
            message = "Object has no vertex groups."
        if (src_type == type_uv or dst_type == type_uv) and mesh.uv_layers is None:
            message = "Object has no uv layers."

    # validate src
    if get_src and message is None:
        if src_type == type_vcol:
            vcol = get_vcol_by_name(mesh, src_id)
            if vcol is not None:
                rv['src_vcol'] = vcol
                rv['src_channel_idx'] = channel_id_to_idx(settings.src_channel_id)
            else:
                message = "Src color layer is not valid."
        elif src_type == type_uv:
            if src_id in mesh.uv_layers:
                rv['src_uv'] = mesh.uv_layers[src_id]
            else:
                message = "Src UV layer is not valid."            
        else:
            src_vgroup_idx = -1
            for group in obj.vertex_groups:
                if group.name == src_id:
                    src_vgroup_idx = group.index
                    rv['src_vgroup_idx'] = src_vgroup_idx
                    break
            if src_vgroup_idx < 0:
                message = "Src vertex group is not valid."

    # validate dst
    if get_dst and message is None:
        if dst_type == type_vcol:
            vcol = get_vcol_by_name(mesh, dst_id)
            if vcol is not None:
                rv['dst_vcol'] = vcol
                rv['dst_channel_idx'] = channel_id_to_idx(settings.dst_channel_id)
            else:
                message = "Dst color layer is not valid."
        elif dst_type == type_uv:
            if dst_id in mesh.uv_layers:
                rv['dst_uv'] = mesh.uv_layers[dst_id]
            else:
                message = "Dst UV layer is not valid." 
        else:
            dst_vgroup_idx = -1
            for group in obj.vertex_groups:
                if group.name == dst_id:
                    dst_vgroup_idx = group.index
                    rv['dst_vgroup_idx'] = dst_vgroup_idx
                    break
            if dst_vgroup_idx < 0:
                message = "Dst vertex group is not valid."

    if get_src and get_dst and message is None:
        if 'src_vcol' in rv and 'dst_vcol' in rv and len(rv['src_vcol'].data) != len(rv['dst_vcol'].data):
            message = "Src and Dst color layers have different domains (Vertex vs Face Corner)."

    rv['error'] = message
    return rv


def color_balance_selected(mesh, vcol, shadows, midtones, highlights, active_channels, perceptual=False):
    """
    Adjust color balance in shadows, midtones, and highlights.
    """
    def apply_balance(c, shadows, midtones, highlights):
        result = list(c)
        for i in range(3):  # R, G, B
            val = _linear_channel_to_srgb(c[i]) if perceptual else c[i]
            val_c = max(0.0, min(1.0, val))
            shadow_weight = 1.0 - val_c
            highlight_weight = val_c
            midtone_weight = 1.0 - abs(val_c - 0.5) * 2
            adjustment = (
                shadows[i] * shadow_weight * 0.5 +
                midtones[i] * midtone_weight * 0.5 +
                highlights[i] * highlight_weight * 0.5
            )
            out = max(0.0, min(1.0, val + adjustment))
            result[i] = _srgb_channel_to_linear(out) if perceptual else out
        return result
    
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        new_c = apply_balance(c, shadows, midtones, highlights)
        for i in range(3):
            if channel_mask[i]:
                c[i] = new_c[i]
        vcol_data[idx].color = c

    mesh.update()


def adjust_exposure_selected(mesh, vcol, exposure, gamma, active_channels):
    """
    Adjust exposure and gamma of vertex colors.
    
    Args:
        mesh: Blender mesh data
        vcol: Vertex color layer
        exposure: Exposure adjustment in stops (-5 to 5)
        gamma: Gamma correction (0.1 to 10, 1.0 = no change)
        active_channels: Set of active channel IDs
    """
    # Calculate exposure multiplier (2^exposure)
    exp_mult = pow(2.0, exposure)
    # Gamma is applied as value^(1/gamma)
    gamma_inv = 1.0 / gamma if gamma != 0 else 1.0
    
    def apply_exposure_gamma(val, exp_mult, gamma_inv):
        """Apply exposure and gamma to a single value."""
        # Apply exposure first
        val = val * exp_mult
        # Apply gamma correction
        if val > 0:
            val = pow(val, gamma_inv)
        # Clamp to valid range
        return max(0.0, min(1.0, val))
    
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        for i in range(3):
            if channel_mask[i]:
                c[i] = apply_exposure_gamma(c[i], exp_mult, gamma_inv)
        vcol_data[idx].color = c

    mesh.update()


def adjust_contrast_selected(mesh, vcol, contrast, active_channels, perceptual=False):
    """
    Adjust contrast of vertex colors around midpoint 0.5.
    """
    def apply_contrast(val, contrast):
        v = _linear_channel_to_srgb(val) if perceptual else val
        result = max(0.0, min(1.0, (v - 0.5) * contrast + 0.5))
        return _srgb_channel_to_linear(result) if perceptual else result
    
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        for i in range(3):
            if channel_mask[i]:
                c[i] = apply_contrast(c[i], contrast)
        vcol_data[idx].color = c

    mesh.update()


def adjust_vibrance_selected(mesh, vcol, vibrance, active_channels, perceptual=False):
    """
    Adjust vibrance of vertex colors (smart saturation).
    Unlike saturation, vibrance affects less-saturated colors more.
    """
    def apply_vibrance(r, g, b, vibrance):
        if perceptual:
            r, g, b = _linear_channel_to_srgb(r), _linear_channel_to_srgb(g), _linear_channel_to_srgb(b)
        max_c = max(r, g, b)
        min_c = min(r, g, b)
        current_sat = max(0.0, min(1.0, (max_c - min_c) / max_c)) if max_c > 0 else 0.0
        factor = 1.0 + vibrance * (1.0 - current_sat)
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        out = (
            max(0.0, min(1.0, lum + (r - lum) * factor)),
            max(0.0, min(1.0, lum + (g - lum) * factor)),
            max(0.0, min(1.0, lum + (b - lum) * factor)),
        )
        if perceptual:
            return tuple(_srgb_channel_to_linear(v) for v in out)
        return out
    
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        new_r, new_g, new_b = apply_vibrance(c[0], c[1], c[2], vibrance)
        if channel_mask[0]: c[0] = new_r
        if channel_mask[1]: c[1] = new_g
        if channel_mask[2]: c[2] = new_b
        vcol_data[idx].color = c

    mesh.update()


def adjust_levels_selected(mesh, vcol, in_black, in_white, out_black, out_white, gamma, active_channels, perceptual=False):
    """
    Adjust levels of vertex colors (like Photoshop Levels).
    """
    def apply_levels(val, in_black, in_white, out_black, out_white, gamma):
        v = _linear_channel_to_srgb(val) if perceptual else val
        in_range = in_white - in_black
        if in_range == 0:
            result = out_black
        else:
            normalized = max(0.0, min(1.0, (v - in_black) / in_range))
            if gamma != 1.0 and normalized > 0:
                normalized = pow(normalized, 1.0 / gamma)
            result = max(0.0, min(1.0, out_black + normalized * (out_white - out_black)))
        return _srgb_channel_to_linear(result) if perceptual else result
    
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        for i in range(3):
            if channel_mask[i]:
                c[i] = apply_levels(c[i], in_black, in_white, out_black, out_white, gamma)
        vcol_data[idx].color = c

    mesh.update()


def fill_selected_color(mesh, vcol, color, active_channels):
    """
    Fill vertex colors with a specific color.
    
    Args:
        mesh: Blender mesh data
        vcol: Vertex color layer
        color: Color to fill (R, G, B)
        active_channels: Set of active channel IDs
    """
    vcol_data = vcol.data
    channel_mask = [red_id in active_channels, green_id in active_channels, blue_id in active_channels]
    
    fill_color = [color[0], color[1], color[2]]

    for idx in get_target_color_indices(mesh, vcol):
        c = list(vcol_data[idx].color)
        for i in range(3):
            if channel_mask[i]:
                c[i] = fill_color[i]
        vcol_data[idx].color = c

    mesh.update()


def get_vcm_color_ramp_node(context, create=True):
    """
    Get or create a Color Ramp node stored in a hidden NodeGroup.
    This is used to persist gradient settings.
    """
    node_groups = getattr(bpy.data, "node_groups", None)
    if node_groups is None:
        return None
    group_name = '.VCM_Data'
    node_group = node_groups.get(group_name)
    
    if not node_group:
        if not create:
            return None
        # Create new node group
        node_group = node_groups.new(group_name, 'ShaderNodeTree')
        node_group.use_fake_user = True
    
    # Check for the Color Ramp node
    node_name = 'GradientRamp'
    ramp_node = node_group.nodes.get(node_name)
    
    if not ramp_node:
        if not create:
            return None
        ramp_node = node_group.nodes.new('ShaderNodeValToRGB')
        ramp_node.name = node_name
        ramp_node.label = "VCM Gradient"
    
    return ramp_node


def sync_colors_to_ramp(context, c0, c1, create=False):
    ramp_node = get_vcm_color_ramp_node(context, create=create)
    if not ramp_node or len(ramp_node.color_ramp.elements) < 2:
        return
    elements = ramp_node.color_ramp.elements
    col0 = Color(c0[:3])
    col1 = Color(c1[:3])
    if not BLENDER_5_0:
        srgb_to_linear(col0)
        srgb_to_linear(col1)
    elements[0].color = (col0.r, col0.g, col0.b, elements[0].color[3])
    elements[-1].color = (col1.r, col1.g, col1.b, elements[-1].color[3])


def read_ramp_endpoints(context):
    ramp_node = get_vcm_color_ramp_node(context, create=False)
    if not ramp_node or len(ramp_node.color_ramp.elements) < 2:
        return None
    elements = ramp_node.color_ramp.elements
    col0 = Color(elements[0].color[:3])
    col1 = Color(elements[-1].color[:3])
    if not BLENDER_5_0:
        linear_to_srgb(col0)
        linear_to_srgb(col1)
    return (col0.r, col0.g, col0.b), (col1.r, col1.g, col1.b)


_ramp_sync_state = None


def _colors_close(a, b, eps=1e-4):
    return all(abs(x - y) <= eps for x, y in zip(a, b))


def _tag_ui_redraw(context):
    wm = getattr(context, "window_manager", None)
    if wm is None:
        return
    for win in getattr(wm, "windows", ()):
        screen = getattr(win, "screen", None)
        if screen is None:
            continue
        for area in getattr(screen, "areas", ()):
            if area.type in {'VIEW_3D', 'PROPERTIES', 'TOPBAR'}:
                area.tag_redraw()


def reset_ramp_sync_state(context=None):
    global _ramp_sync_state
    _ramp_sync_state = None
    if context is None:
        return
    src = get_paint_color_source(context)
    endpoints = read_ramp_endpoints(context)
    if src is not None and endpoints is not None:
        _ramp_sync_state = (tuple(src.color[:3]), tuple(src.secondary_color[:3]), endpoints[0], endpoints[1])


def sync_ramp_brush_live(context=None):
    """Live bidirectional sync between Color Ramp endpoints and brush colors while in Ramp mode."""
    global _ramp_sync_state
    if context is None:
        context = bpy.context
    if context is None or not hasattr(context, "scene") or context.scene is None:
        _ramp_sync_state = None
        return None
    settings = getattr(context.scene, "vertex_color_master_settings", None)
    if settings is None or getattr(settings, "brush_color_mode", 'COLOR') != 'RAMP':
        _ramp_sync_state = None
        return None
    obj = getattr(context, "active_object", None)
    if obj is None or obj.type != 'MESH' or obj.mode != 'VERTEX_PAINT':
        return 0.5
    if get_isolated_channel_ids(get_active_vcol(obj.data)) is not None:
        return 0.25

    src = get_paint_color_source(context)
    endpoints = read_ramp_endpoints(context)
    if src is None or endpoints is None:
        return 0.2

    bc = (tuple(src.color[:3]), tuple(src.secondary_color[:3]))
    if _ramp_sync_state is None:
        _ramp_sync_state = (bc[0], bc[1], endpoints[0], endpoints[1])
        return 0.12

    last_b0, last_b1, last_r0, last_r1 = _ramp_sync_state
    ramp_changed = not (_colors_close(endpoints[0], last_r0) and _colors_close(endpoints[1], last_r1))
    brush_changed = not (_colors_close(bc[0], last_b0) and _colors_close(bc[1], last_b1))

    if ramp_changed:
        src.color, src.secondary_color = endpoints[0], endpoints[1]
        _ramp_sync_state = (endpoints[0], endpoints[1], endpoints[0], endpoints[1])
        _tag_ui_redraw(context)
    elif brush_changed:
        sync_colors_to_ramp(context, bc[0], bc[1], create=False)
        new_rc = read_ramp_endpoints(context) or endpoints
        _ramp_sync_state = (bc[0], bc[1], new_rc[0], new_rc[1])
        _tag_ui_redraw(context)
    return 0.12


def ensure_ramp_sync_timer():
    timers = getattr(bpy.app, "timers", None)
    if timers is None:
        return
    is_reg = getattr(timers, "is_registered", None)
    if is_reg and is_reg(sync_ramp_brush_live):
        return
    timers.register(sync_ramp_brush_live, first_interval=0.12)


def stop_ramp_sync_timer():
    global _ramp_sync_state
    _ramp_sync_state = None
    timers = getattr(bpy.app, "timers", None)
    if timers is None:
        return
    is_reg = getattr(timers, "is_registered", None)
    unreg = getattr(timers, "unregister", None)
    if is_reg and unreg and is_reg(sync_ramp_brush_live):
        unreg(sync_ramp_brush_live)


def shape_gradient_t(t_raw, bias=0.0):
    """Clamp to [0, 1] and apply symmetric bias (-1..1, 0 = unchanged)."""
    t = max(0.0, min(t_raw, 1.0))
    if bias != 0.0 and 0.0 < t < 1.0:
        t = pow(t, pow(2.0, -2.0 * bias))
    return t


def apply_gradient_from_t(context, mesh, vcol, vert_t, start_color, end_color,
                          use_hue_blend=False, use_ramp=False, perceptual_blend=False,
                          apply_alpha=False, bias=0.0, respect_face_mask=True):
    """Evaluate shaped gradient colors per vertex and write to CORNER or POINT attribute."""
    isolate = get_isolated_channel_ids(vcol)

    if use_hue_blend:
        sc = Color(start_color[:3])
        ec = Color(end_color[:3])
        c1_hue, c2_hue = sc.h, ec.h
        hue_separation = c2_hue - c1_hue
        if hue_separation > 0.5:
            hue_separation -= 1.0
        elif hue_separation < -0.5:
            hue_separation += 1.0
        c1_sat = sc.s
        sat_separation = ec.s - c1_sat
        c1_val = sc.v
        val_separation = ec.v - c1_val

    ramp_node = get_vcm_color_ramp_node(context, create=False) if use_ramp else None
    if use_ramp and ramp_node is None:
        ramp_node = get_vcm_color_ramp_node(context, create=True)

    # Blender 5.0 made brush.color scene-linear; ColorRamp.evaluate and color_attributes.data.color are always scene-linear.
    color_is_srgb = (not use_ramp) and (not BLENDER_5_0)
    target_is_srgb = not USE_COLOR_ATTRIBUTES
    work_is_srgb = perceptual_blend and (not use_hue_blend)
    if not use_ramp and not use_hue_blend:
        s_col = Color(start_color[:3])
        e_col = Color(end_color[:3])
        if color_is_srgb != work_is_srgb:
            (srgb_to_linear if color_is_srgb else linear_to_srgb)(s_col)
            (srgb_to_linear if color_is_srgb else linear_to_srgb)(e_col)
        start_color = (s_col.r, s_col.g, s_col.b)
        end_color = (e_col.r, e_col.g, e_col.b)
        result_is_srgb = work_is_srgb
    elif use_ramp:
        result_is_srgb = work_is_srgb
    else:
        result_is_srgb = color_is_srgb
    need_color_convert = result_is_srgb != target_is_srgb
    write_alpha = apply_alpha and use_ramp and (not isolate)

    vert_colors = {}
    saved_ramp_colors = None
    cr = ramp_node.color_ramp if (use_ramp and ramp_node) else None
    try:
        # Temporarily convert stops to sRGB so Blender evaluates all ramp modes perceptually.
        if cr is not None and work_is_srgb:
            saved_ramp_colors = [tuple(e.color) for e in cr.elements]
            for e in cr.elements:
                sc = Color(e.color[:3])
                linear_to_srgb(sc)
                e.color = (sc.r, sc.g, sc.b, e.color[3])

        for vi, t_raw in vert_t.items():
            t = shape_gradient_t(t_raw, bias=bias)
            color = Color((1, 0, 0))
            alpha = None
            if cr is not None:
                rgba = cr.evaluate(t)
                color.r, color.g, color.b = rgba[0], rgba[1], rgba[2]
                if write_alpha:
                    alpha = rgba[3]
            elif use_hue_blend:
                color.h = fmod(1.0 + c1_hue + hue_separation * t, 1.0)
                color.s = c1_sat + sat_separation * t
                color.v = c1_val + val_separation * t
            else:
                color.r = start_color[0] + (end_color[0] - start_color[0]) * t
                color.g = start_color[1] + (end_color[1] - start_color[1]) * t
                color.b = start_color[2] + (end_color[2] - start_color[2]) * t

            if need_color_convert:
                (srgb_to_linear if result_is_srgb else linear_to_srgb)(color)

            if isolate:
                val = rgb_to_luminosity((color.r, color.g, color.b))
                vert_colors[vi] = (val, val, val, None)
            else:
                vert_colors[vi] = (color.r, color.g, color.b, alpha)
    finally:
        if cr is not None and saved_ramp_colors is not None:
            for e, col in zip(cr.elements, saved_ramp_colors):
                e.color = col

    vcol_data = vcol.data
    use_face_mask = respect_face_mask and mesh.use_paint_mask
    if is_point_domain(vcol):
        if use_face_mask:
            selected_verts = {vi for poly in mesh.polygons if poly.select for vi in poly.vertices}
            target_items = ((vi, rgba) for vi, rgba in vert_colors.items() if vi in selected_verts)
        else:
            target_items = vert_colors.items()
        for idx, rgba in target_items:
            c = list(vcol_data[idx].color)
            c[0], c[1], c[2] = rgba[0], rgba[1], rgba[2]
            if rgba[3] is not None and len(c) > 3:
                c[3] = rgba[3]
            vcol_data[idx].color = c
    elif use_face_mask:
        loops = mesh.loops
        for poly in mesh.polygons:
            if poly.select:
                for li in poly.loop_indices:
                    rgba = vert_colors.get(loops[li].vertex_index)
                    if rgba is not None:
                        c = list(vcol_data[li].color)
                        c[0], c[1], c[2] = rgba[0], rgba[1], rgba[2]
                        if rgba[3] is not None and len(c) > 3:
                            c[3] = rgba[3]
                        vcol_data[li].color = c
    else:
        for li, loop in enumerate(mesh.loops):
            rgba = vert_colors.get(loop.vertex_index)
            if rgba is not None:
                c = list(vcol_data[li].color)
                c[0], c[1], c[2] = rgba[0], rgba[1], rgba[2]
                if rgba[3] is not None and len(c) > 3:
                    c[3] = rgba[3]
                vcol_data[li].color = c

    mesh.update()


def _build_vertex_adjacency(mesh):
    n = len(mesh.vertices)
    adj = [[] for _ in range(n)]
    for edge in mesh.edges:
        a, b = edge.vertices[0], edge.vertices[1]
        adj[a].append(b)
        adj[b].append(a)
    return adj


def _smooth_vertex_scalars(values, adj, iterations):
    if iterations <= 0 or not values:
        return values
    cur = dict(values)
    for _ in range(iterations):
        nxt = {}
        for vi, val in cur.items():
            total = val
            count = 1
            for nb in adj[vi]:
                nv = cur.get(nb)
                if nv is not None:
                    total += nv
                    count += 1
            nxt[vi] = total / count
        cur = nxt
    return cur


def get_seed_vertices(mesh):
    """Collect seed vertex indices from vertex/face paint mask (or any selected verts)."""
    if mesh.use_paint_mask:
        seeds = {vi for poly in mesh.polygons if poly.select for vi in poly.vertices}
        if seeds:
            return sorted(seeds)
    if mesh.use_paint_mask_vertex:
        seeds = [i for i, v in enumerate(mesh.vertices) if v.select]
        if seeds:
            return seeds
    return [i for i, v in enumerate(mesh.vertices) if v.select]


def _dijkstra_distances(world_co, adj, seeds):
    n = len(world_co)
    dist = {}
    heap = []
    for s in seeds:
        if 0 <= s < n and s not in dist:
            dist[s] = 0.0
            heap.append((0.0, s))
    heapq.heapify(heap)
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        pu = world_co[u]
        for v in adj[u]:
            nd = d + (world_co[v] - pu).length
            if v not in dist or nd < dist[v]:
                dist[v] = nd
                heapq.heappush(heap, (nd, v))
    return dist


def project_points_to_polyline_t(points, poly_pts, mode='ALONG', width=0.0):
    """Project 2D or 3D points onto a polyline: ALONG (s/len) or RIBBON (dist/width)."""
    if len(poly_pts) < 2:
        return {}
    seg_lens = []
    cum_lens = [0.0]
    total = 0.0
    for i in range(len(poly_pts) - 1):
        sl = (poly_pts[i + 1] - poly_pts[i]).length
        seg_lens.append(sl)
        total += sl
        cum_lens.append(total)
    if total <= 0.0:
        return {}
    w = width if width > 0.0 else total * 0.25
    out = {}
    for idx, p in enumerate(points):
        best_d2 = float('inf')
        best_s = 0.0
        for i in range(len(seg_lens)):
            a = poly_pts[i]
            ab = poly_pts[i + 1] - a
            l2 = ab.length_squared
            u = 0.0 if l2 == 0.0 else max(0.0, min(1.0, (p - a).dot(ab) / l2))
            proj = a + ab * u
            d2 = (p - proj).length_squared
            if d2 < best_d2:
                best_d2 = d2
                best_s = cum_lens[i] + seg_lens[i] * u
        out[idx] = (best_s / total) if mode == 'ALONG' else (sqrt(best_d2) / w)
    return out


def compute_selection_gradient_t(obj, seeds, mode='SURFACE', max_dist=0.0, smooth_iters=0):
    """Compute normalized distance field [0..1] from seed vertices using Dijkstra or KDTree."""
    mesh = obj.data
    n = len(mesh.vertices)
    if n == 0 or not seeds:
        return {}

    mw = obj.matrix_world
    world_co = [mw @ v.co for v in mesh.vertices]

    adj = None
    if mode == 'SURFACE':
        adj = _build_vertex_adjacency(mesh)
        dist = _dijkstra_distances(world_co, adj, seeds)
    else:
        from mathutils.kdtree import KDTree
        kd = KDTree(len(seeds))
        for i, s in enumerate(seeds):
            kd.insert(world_co[s], i)
        kd.balance()
        dist = {i: kd.find(world_co[i])[2] for i in range(n)}

    if smooth_iters > 0:
        if adj is None:
            adj = _build_vertex_adjacency(mesh)
        dist = _smooth_vertex_scalars(dist, adj, smooth_iters)

    norm = max_dist if max_dist > 0.0 else (max(dist.values()) if dist else 0.0)
    if norm <= 0.0:
        return {vi: 0.0 for vi in dist}
    return {vi: d / norm for vi, d in dist.items()}


def compute_shape_gradient_t(obj, mode='AXIS', axis='Z', space='LOCAL', angle_offset=0.0,
                             light_dir=(0.0, 0.0, 1.0), view_dir=(0.0, 0.0, 1.0), power=1.0,
                             boundary_source='BOTH', max_dist=0.0, smooth_iters=0):
    """Compute procedural scalar gradient field [0..1] for Axis/Cylindrical/Radial/Light/Rim/Boundary."""
    mesh = obj.data
    n = len(mesh.vertices)
    if n == 0:
        return {}
    mw = obj.matrix_world
    coords = [mw @ v.co for v in mesh.vertices] if space == 'WORLD' else [v.co for v in mesh.vertices]
    ax = {'X': 0, 'Y': 1, 'Z': 2}.get(axis, 2)
    o0, o1 = ((1, 2) if ax == 0 else (0, 2) if ax == 1 else (0, 1))

    if mode == 'AXIS':
        vals = [p[ax] for p in coords]
        mn, mx = min(vals), max(vals)
        span = mx - mn
        return {i: (0.0 if span <= 0.0 else (v - mn) / span) for i, v in enumerate(vals)}

    if mode in {'CYLINDRICAL', 'RADIAL'}:
        c0 = 0.5 * (min(p[o0] for p in coords) + max(p[o0] for p in coords))
        c1 = 0.5 * (min(p[o1] for p in coords) + max(p[o1] for p in coords))
        if mode == 'CYLINDRICAL':
            off = radians(angle_offset)
            return {i: ((atan2(p[o1] - c1, p[o0] - c0) + off + pi) / (2.0 * pi)) % 1.0 for i, p in enumerate(coords)}
        dists = [hypot(p[o0] - c0, p[o1] - c1) for p in coords]
        mx = max(dists) if dists else 0.0
        return {i: (0.0 if mx <= 0.0 else d / mx) for i, d in enumerate(dists)}

    if mode in {'DIRECTIONAL', 'RIM'}:
        if mode == 'RIM' or space == 'WORLD':
            nmat = mw.inverted().transposed().to_3x3() if abs(mw.determinant()) > 1e-12 else mw.to_3x3()
        else:
            nmat = None
        ref = Vector(view_dir if mode == 'RIM' else light_dir)
        ref = ref.normalized() if ref.length_squared > 0.0 else Vector((0.0, 0.0, 1.0))
        out = {}
        for i, v in enumerate(mesh.vertices):
            vn = (nmat @ v.normal) if nmat is not None else v.normal
            if vn.length_squared == 0.0:
                out[i] = 0.0
                continue
            vn = vn.normalized()
            if mode == 'RIM':
                val = max(0.0, min(1.0, 1.0 - abs(vn.dot(ref))))
                out[i] = pow(val, max(0.05, power))
            else:
                out[i] = (vn.dot(ref) + 1.0) * 0.5
        return out

    # BOUNDARY / SEAM geodesic distance
    seeds = set()
    if boundary_source in {'BOUNDARY', 'BOTH'}:
        edge_counts = {}
        for poly in mesh.polygons:
            pv = poly.vertices
            ln = len(pv)
            for k in range(ln):
                a, b = pv[k], pv[(k + 1) % ln]
                ek = (a, b) if a < b else (b, a)
                edge_counts[ek] = edge_counts.get(ek, 0) + 1
        for (a, b), cnt in edge_counts.items():
            if cnt == 1:
                seeds.add(a)
                seeds.add(b)
    if boundary_source in {'SEAM', 'BOTH'}:
        for e in mesh.edges:
            if getattr(e, "use_seam", False):
                seeds.add(e.vertices[0])
                seeds.add(e.vertices[1])
    if not seeds:
        return {}
    world_co = coords if space == 'WORLD' else [mw @ v.co for v in mesh.vertices]
    adj = _build_vertex_adjacency(mesh)
    dist = _dijkstra_distances(world_co, adj, sorted(seeds))
    if smooth_iters > 0:
        dist = _smooth_vertex_scalars(dist, adj, smooth_iters)
    norm = max_dist if max_dist > 0.0 else (max(dist.values()) if dist else 0.0)
    if norm <= 0.0:
        return {vi: 0.0 for vi in dist}
    return {vi: d / norm for vi, d in dist.items()}


def apply_triangle_gradient(mesh, vcol, vert_weights, color_a, color_b, color_c, perceptual_blend=False):
    """Apply barycentric 3-color triangle gradient to CORNER or POINT attribute."""
    isolate = get_isolated_channel_ids(vcol)
    color_is_srgb = not BLENDER_5_0
    target_is_srgb = not USE_COLOR_ATTRIBUTES
    work_is_srgb = perceptual_blend
    cols = []
    for raw in (color_a, color_b, color_c):
        col = Color(raw[:3])
        if color_is_srgb != work_is_srgb:
            (srgb_to_linear if color_is_srgb else linear_to_srgb)(col)
        cols.append((col.r, col.g, col.b))
    need_convert = work_is_srgb != target_is_srgb

    vert_colors = {}
    for vi, (u, v, w) in vert_weights.items():
        col = Color((
            cols[0][0] * u + cols[1][0] * v + cols[2][0] * w,
            cols[0][1] * u + cols[1][1] * v + cols[2][1] * w,
            cols[0][2] * u + cols[1][2] * v + cols[2][2] * w,
        ))
        if need_convert:
            (srgb_to_linear if work_is_srgb else linear_to_srgb)(col)
        if isolate:
            lum = rgb_to_luminosity((col.r, col.g, col.b))
            vert_colors[vi] = (lum, lum, lum)
        else:
            vert_colors[vi] = (col.r, col.g, col.b)

    vcol_data = vcol.data
    is_pt = is_point_domain(vcol)
    loops = mesh.loops
    for idx in get_target_color_indices(mesh, vcol):
        vi = idx if is_pt else loops[idx].vertex_index
        rgb = vert_colors.get(vi)
        if rgb is None:
            continue
        c = list(vcol_data[idx].color)
        c[0], c[1], c[2] = rgb[0], rgb[1], rgb[2]
        vcol_data[idx].color = c
    mesh.update()


def _build_onb(n):
    """Branchless Duff et al. orthonormal basis around unit normal `n`."""
    sign = 1.0 if n.z >= 0.0 else -1.0
    a = -1.0 / (sign + n.z)
    b = n.x * n.y * a
    t1 = Vector((1.0 + sign * n.x * n.x * a, sign * b, -sign * n.x))
    t2 = Vector((b, sign + n.y * n.y * a, -n.y))
    return t1, t2


def _fibonacci_cosine_hemisphere(samples):
    """Low-discrepancy cosine-weighted hemisphere directions (local +Z up)."""
    golden = pi * (3.0 - sqrt(5.0))
    dirs = []
    for i in range(samples):
        u = (i + 0.5) / samples
        r = sqrt(u)
        z = sqrt(max(0.0, 1.0 - u))
        theta = golden * i
        dirs.append((r * cos(theta), r * sin(theta), z))
    return dirs


def compute_vertex_ao(obj, samples=24, distance=1.0, strength=1.0, gamma=1.0,
                      smooth_iters=0, two_sided=False):
    """Compute per-vertex raycast AO using BVHTree + cosine-weighted Fibonacci hemisphere."""
    from mathutils.bvhtree import BVHTree

    mesh = obj.data
    n_verts = len(mesh.vertices)
    if n_verts == 0:
        return {}

    mw = obj.matrix_world
    world_verts = [mw @ v.co for v in mesh.vertices]
    polys = [tuple(p.vertices) for p in mesh.polygons]
    if not polys:
        return {i: 1.0 for i in range(n_verts)}

    normal_mat = mw.inverted().transposed().to_3x3() if abs(mw.determinant()) > 1e-12 else mw.to_3x3()
    bvh = BVHTree.FromPolygons(world_verts, polys)
    local_dirs = _fibonacci_cosine_hemisphere(max(1, samples))
    max_dist = max(1e-5, distance)
    bias = min(0.01, max(1e-4, max_dist * 0.001))

    def trace_side(origin_base, normal):
        t1, t2 = _build_onb(normal)
        origin = origin_base + normal * bias
        occ = 0.0
        for lx, ly, lz in local_dirs:
            direction = t1 * lx + t2 * ly + normal * lz
            hit = bvh.ray_cast(origin, direction, max_dist)
            if hit[0] is not None:
                occ += 1.0 - (hit[3] / max_dist)
        return 1.0 - (occ / len(local_dirs))

    ao = {}
    for vi, vert in enumerate(mesh.vertices):
        n = (normal_mat @ vert.normal).normalized()
        if n.length == 0.0:
            ao[vi] = 1.0
            continue
        p = world_verts[vi]
        val = trace_side(p, n)
        if two_sided:
            val = (val + trace_side(p, -n)) * 0.5
        val = max(0.0, min(1.0, val))
        if strength != 1.0:
            val = max(0.0, min(1.0, 1.0 - (1.0 - val) * strength))
        if gamma != 1.0 and val > 0.0:
            val = pow(val, gamma)
        ao[vi] = max(0.0, min(1.0, val))

    if smooth_iters > 0:
        ao = _smooth_vertex_scalars(ao, _build_vertex_adjacency(mesh), smooth_iters)
    return ao


def apply_ao_to_vcol(mesh, vcol, ao_by_vert, active_channels, blend_mode='REPLACE'):
    """Write per-vertex AO values into CORNER or POINT attribute respecting paint masks."""
    vcol_data = vcol.data
    r, g, b, a = (red_id in active_channels, green_id in active_channels,
                  blue_id in active_channels, alpha_id in active_channels)
    is_pt = is_point_domain(vcol)
    loops = mesh.loops
    for idx in get_target_color_indices(mesh, vcol):
        vi = idx if is_pt else loops[idx].vertex_index
        ao = ao_by_vert.get(vi)
        if ao is None:
            continue
        c = list(vcol_data[idx].color)
        if blend_mode == 'MULTIPLY':
            if r: c[0] *= ao
            if g: c[1] *= ao
            if b: c[2] *= ao
            if a and len(c) > 3: c[3] *= ao
        else:
            if r: c[0] = ao
            if g: c[1] = ao
            if b: c[2] = ao
            if a and len(c) > 3: c[3] = ao
        vcol_data[idx].color = c
    mesh.update()
