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
from bpy.props import *
from mathutils import Color
from .vcm_globals import *
from .vcm_helpers import (
    get_isolated_channel_ids,
    sync_colors_to_ramp,
    read_ramp_endpoints,
    reset_ramp_sync_state,
    ensure_ramp_sync_timer,
    stop_ramp_sync_timer,
)
from .vcm_compat import (
    get_active_vcol,
    get_paint_color_source,
    get_vertex_colors,
    has_vertex_colors,
    iter_vertex_colors,
)

# VERTEXCOLORMASTER_Properties
class VertexColorMasterProperties(bpy.types.PropertyGroup):

    def update_active_channels(self, context):
        obj = context.active_object
        is_isolated = (obj is not None and obj.type == 'MESH'
                       and get_isolated_channel_ids(get_active_vcol(obj.data)) is not None)
        if self.brush_color_mode != 'COLOR' or is_isolated or not self.match_brush_to_active_channels:
            return None

        active_channels = self.active_channels

        # set draw color based on mask
        draw_color = [0.0, 0.0, 0.0]
        if red_id in active_channels:
            draw_color[0] = 1.0
        if green_id in active_channels:
            draw_color[1] = 1.0
        if blue_id in active_channels:
            draw_color[2] = 1.0

        brush = get_paint_color_source(context)
        if brush is not None:
            brush.color = draw_color

        return None

    def update_brush_color_mode(self, context):
        src = get_paint_color_source(context)
        obj = context.active_object
        is_isolated = (obj is not None and obj.type == 'MESH'
                       and get_isolated_channel_ids(get_active_vcol(obj.data)) is not None)
        if is_isolated:
            return None

        if self.brush_color_mode == 'RAMP':
            if src is not None:
                sync_colors_to_ramp(context, src.color, src.secondary_color, create=True)
            reset_ramp_sync_state(context)
            ensure_ramp_sync_timer()
        else:
            stop_ramp_sync_timer()
            if src is not None:
                endpoints = read_ramp_endpoints(context)
                if endpoints is not None:
                    src.color, src.secondary_color = endpoints

        return None

    def update_brush_value_isolate(self, context):
        brush = get_paint_color_source(context)
        if brush is None:
            return None
        v1 = self.brush_value_isolate
        v2 = self.brush_secondary_value_isolate
        brush.color = Color((v1, v1, v1))
        brush.secondary_color = Color((v2, v2, v2))

        return None

    active_channels: EnumProperty(
        name="Active Channels",
        options={'ENUM_FLAG'},
        items=channel_items,
        description="Which channels to enable.",
        default={'R', 'G', 'B'},
        update=update_active_channels
    )

    match_brush_to_active_channels: BoolProperty(
        name="Match Active Channels",
        default=True,
        description="Change the brush color to match the active channels.",
        update=update_active_channels
    )

    brush_color_mode: EnumProperty(
        name="Color Mode",
        items=(
            ('COLOR', "Color", "Use primary and secondary RGB brush colors"),
            ('RAMP', "Ramp", "Use multi-stop Color Ramp for gradients"),
        ),
        default='COLOR',
        update=update_brush_color_mode,
    )

    # Used only to store the color between RGBA and isolate modes
    brush_color: FloatVectorProperty(
        name="Brush Color",
        description="Brush primary color.",
        default=(1, 0, 0)
    )

    brush_secondary_color: FloatVectorProperty(
        name="Brush Secondary Color",
        description="Brush secondary color.",
        default=(1, 0, 0)
    )

    # Replacement for color in the isolate mode UI
    brush_value_isolate: FloatProperty(
        name="Brush Value",
        description="Value of the brush color.",
        default=1.0,
        min=0.0, max=1.0,
        update=update_brush_value_isolate
    )

    brush_secondary_value_isolate: FloatProperty(
        name="Brush Value",
        description="Value of the brush secondary color.",
        default=0.0,
        min=0.0, max=1.0,
        update=update_brush_value_isolate
    )

    def vcol_layer_items(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            return []
        mesh = obj.data

        items = [] if not has_vertex_colors(mesh) else [
            ("{0} {1}".format(type_vcol, vcol.name), 
             vcol.name, "") for vcol in iter_vertex_colors(mesh)]
        ext = [] if obj.vertex_groups is None else [
            ("{0} {1}".format(type_vgroup, group.name),
             "W: " + group.name, "") for group in obj.vertex_groups]
        items.extend(ext)
        ext = [] if mesh.uv_layers is None else [
            ("{0} {1}".format(type_uv, uv.name),
             "UV: " + uv.name, "") for uv in mesh.uv_layers]
        items.extend(ext)
        ext = [("{0} {1}".format(type_normal, "Normals"), "Normals", "")]
        items.extend(ext)

        return items

    src_vcol_id: EnumProperty(
        name="Source Layer",
        items=vcol_layer_items,
        description="Source (Src) vertex color layer.",
    )

    src_channel_id: EnumProperty(
        name="Source Channel",
        items=channel_items,
        # default=red_id,
        description="Source (Src) color channel."
    )

    dst_vcol_id: EnumProperty(
        name="Destination Layer",
        items=vcol_layer_items,
        description="Destination (Dst) vertex color layer.",
    )

    dst_channel_id: EnumProperty(
        name="Destination Channel",
        items=channel_items,
        # default=green_id,
        description="Destination (Dst) color channel."
    )

    channel_blend_mode: bpy.props.EnumProperty(
        name="Channel Blend Mode",
        items=channel_blend_mode_items,
        description="Channel blending operation.",
    )

    # Panel expand/collapse state properties
    panel_data_transfer_expanded: BoolProperty(
        name="Data Transfer",
        default=False,
        description="Expand data transfer panel"
    )

    panel_misc_expanded: BoolProperty(
        name="Misc Operations",
        default=False,
        description="Expand misc operations panel"
    )

    panel_brush_tools_expanded: BoolProperty(
        name="Brush Tools",
        default=False,
        description="Expand brush blend modes, strength and quick fill"
    )

    panel_legacy_ops_expanded: BoolProperty(
        name="Legacy Operations",
        default=False,
        description="Expand legacy operations panel"
    )

    panel_palette_expanded: BoolProperty(
        name="Color Palette",
        default=True,
        description="Expand color palette panel"
    )

    panel_snapping_expanded: BoolProperty(
        name="Snapping",
        default=False,
        description="Expand gradient snapping settings"
    )

    grad_snap_geometry_enabled: BoolProperty(
        name="Geometry (Ctrl)",
        default=False,
        description="Snap gradient to mesh elements by default (Ctrl toggles while dragging)"
    )

    grad_snap_targets: EnumProperty(
        name="Targets",
        options={'ENUM_FLAG'},
        items=(
            ('VERTEX', "Verts", "Snap to face vertices"),
            ('EDGE', "Edges", "Snap to edge midpoints"),
            ('FACE', "Faces", "Snap to face centers"),
        ),
        default={'VERTEX'},
        description="Mesh elements used by geometry snap"
    )

    grad_snap_angle_enabled: BoolProperty(
        name="Angle (Shift)",
        default=False,
        description="Snap gradient angle by default (Shift toggles while dragging)"
    )

    grad_snap_angle_step: IntProperty(
        name="Step (°)",
        default=45,
        min=1,
        max=90,
        description="Angle snap increment in degrees"
    )
