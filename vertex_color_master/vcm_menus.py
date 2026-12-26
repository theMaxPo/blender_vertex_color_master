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
from bpy.types import Menu
from bpy.props import *

from .vcm_globals import *
from .vcm_helpers import (
    get_isolated_channel_ids,
    get_layer_info,
    get_vcm_color_ramp_node,
)
from .vcm_compat import (
    get_active_vcol,
    get_paint_color_source,
    has_vertex_colors,
    get_pie_emboss_type,
)


def _draw_collapsible_box(layout, settings, prop, title):
    expanded = getattr(settings, prop)
    col = layout.column(align=True)
    row = col.row(align=True)
    row.alignment = 'LEFT'
    row.prop(settings, prop,
             text=title,
             icon='TRIA_DOWN' if expanded else 'TRIA_RIGHT',
             emboss=False)
    return col if expanded else None


class VERTEXCOLORMASTER_PT_MainPanel(bpy.types.Panel):
    """Add-on for working with vertex color data"""
    bl_label = 'Vertex Color Master'
    bl_idname = 'VERTEXCOLORMASTER_PT_MainPanel'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category =  'VCM'
    bl_context = 'vertexpaint'
    # bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            return
        settings = context.scene.vertex_color_master_settings

        if not get_active_vcol(obj.data):
            layout.label(text="No active vertex color layer")
            return

        # use active mesh active vcol layer name to determine whether or not
        # should we be in isolate mode or not
        isolate = get_isolated_channel_ids(get_active_vcol(obj.data))
        if isolate is not None:
            return self.draw_isolate_mode_layout(context, obj, isolate[0], isolate[1], settings)

        self.draw_standard_layout(context, obj, settings)


    def draw_standard_layout(self, context, obj, settings):
        layout = self.layout

        draw_brush_settings(context, layout, obj, settings)
        draw_active_channel_operations(context, layout, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_brush_tools_expanded', "Brush Tools")
        if box:
            draw_brush_tools(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_palette_expanded', "Color Palette")
        if box:
            draw_palette_settings(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_data_transfer_expanded', "Data Transfer")
        if box:
            draw_src_dst_operations(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_legacy_ops_expanded', "Other Tools")
        if box:
            draw_legacy_operations(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_misc_expanded', "Misc Operations")
        if box:
            draw_misc_operations(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_snapping_expanded', "Snapping")
        if box:
            draw_snapping_settings(box, settings)


    def draw_isolate_mode_layout(self, context, obj, vcol_id, channel_id, settings):
        layout = self.layout

        col = layout.column()
        row = col.row()
        row.label(text="Isolated '{0}.{1}'".format(vcol_id, channel_id))

        col = layout.column(align=True)
        row = col.row(align=True)
        row.operator('paint.vcm_apply_isolated', text="Apply Changes").discard = False
        row = col.row(align=True)
        row.operator('paint.vcm_apply_isolated', text="Discard Changes").discard = True
        layout.separator()

        draw_brush_settings(context, layout, obj, settings, mode='ISOLATE')
        draw_active_channel_operations(context, layout, obj, settings, mode='ISOLATE')

        box = _draw_collapsible_box(layout, settings, 'panel_brush_tools_expanded', "Brush Tools")
        if box:
            draw_brush_tools(context, box, obj, settings, mode='ISOLATE')

        box = _draw_collapsible_box(layout, settings, 'panel_palette_expanded', "Color Palette")
        if box:
            draw_palette_settings(context, box, obj, settings)

        box = _draw_collapsible_box(layout, settings, 'panel_legacy_ops_expanded', "Other Tools")
        if box:
            draw_legacy_operations(context, box, obj, settings, mode='ISOLATE')

        box = _draw_collapsible_box(layout, settings, 'panel_misc_expanded', "Misc Operations")
        if box:
            draw_misc_operations(context, box, obj, settings, mode='ISOLATE')

        box = _draw_collapsible_box(layout, settings, 'panel_snapping_expanded', "Snapping")
        if box:
            draw_snapping_settings(box, settings)


class VERTEXCOLORMASTER_MT_PieMain(Menu):
    # label is displayed at the center of the pie menu.
    bl_label = "Vertex Color Master"
    bl_idname = "VERTEXCOLORMASTER_MT_PieMain"

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and obj.mode == 'VERTEX_PAINT'

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        settings = context.scene.vertex_color_master_settings
        isolate = get_isolated_channel_ids(get_active_vcol(obj.data))
        mode = 'STANDARD' if isolate is None else 'ISOLATE'

        # create top level pie layout
        pie = layout.menu_pie()

        # need container layouts for each pie direction (L,R,B,T,TL,TR,BL,BR order)
        col = pie.column() # Left (W)
        draw_brush_settings(context, col, obj, settings, mode, pie=True)
        draw_brush_tools(context, col, obj, settings, mode, pie=True)

        col = pie.column() # Right (E)
        row = col.row()
        row.emboss = get_pie_emboss_type()
        if isolate is None:
            row.label(text="Color Adjustments")
            col.operator('paint.vcm_live_fill', text='Fill')
            col.operator('paint.vcm_adjust_hsv', text='HSV')
            col.operator('paint.vcm_color_balance', text='Balance')
            col.operator('paint.vcm_exposure', text='Exposure')
            col.operator('paint.vcm_contrast', text='Contrast')
            col.operator('paint.vcm_vibrance', text='Vibrance')
            col.operator('paint.vcm_levels', text='Levels')
        else:
            row.label(text="Channel Ops")
            col.operator('paint.vcm_live_fill', text='Fill')
            col.operator('paint.vcm_fill', text='Clear').value = 0.0
            col.operator('paint.vertex_color_invert', text='Invert')
            col.operator('paint.vcm_blur_channel', text='Blur Channel')
            col.operator('paint.vcm_levels', text='Levels')
            col.operator('paint.vcm_contrast', text='Contrast')
            col.operator('paint.vcm_exposure', text='Exposure')

        col = pie.column() # Bottom (S)
        row = col.row()
        row.emboss = get_pie_emboss_type()
        row.label(text="Quick Ops")
        if isolate is None:
            col.operator('paint.vcm_invert', text='Invert')
            col.operator('paint.vcm_posterize', text='Posterize')
            col.operator('paint.vcm_remap', text='Remap')
            col.operator('paint.vcm_randomize_mesh_island_colors', text='Islands')
            col.operator('paint.vertex_color_dirt', text='Dirty Colors')
        else:
            col.operator('paint.vcm_posterize', text='Posterize')
            col.operator('paint.vcm_remap', text='Remap')
            col.operator('paint.vcm_randomize_mesh_island_colors', text='Islands')

        col = pie.column() # Top (N)
        if isolate is None:
            row = col.row()
            row.emboss = get_pie_emboss_type()
            row.label(text="Gradients")
            col.operator('paint.vcm_gradient', text="Linear Gradient").circular_gradient = False
            col.operator('paint.vcm_gradient', text="Circular Gradient").circular_gradient = True
            col.operator('paint.vcm_gradient_from_selection', text="Selection Gradient")
        else:
            row = col.row()
            row.emboss = get_pie_emboss_type()
            row.label(text="Isolated '{0}.{1}'".format(isolate[0], isolate[1]))
            row = col.row(align=True)
            row.operator('paint.vcm_apply_isolated', text="Apply").discard = False
            row.operator('paint.vcm_apply_isolated', text="Discard").discard = True
            col.operator('paint.vcm_gradient', text="Linear Gradient").circular_gradient = False
            col.operator('paint.vcm_gradient', text="Circular Gradient").circular_gradient = True
            col.operator('paint.vcm_gradient_from_selection', text="Selection Gradient")

        if isolate is None:
            col = pie.column() # Top-Left (NW)
            row = col.row()
            row.emboss = get_pie_emboss_type()
            row.label(text="Isolate Channel")
            row = col.row(align=True)
            row.operator('paint.vcm_isolate_channel', text="R").src_channel_id = red_id
            row.operator('paint.vcm_isolate_channel', text="G").src_channel_id = green_id
            row.operator('paint.vcm_isolate_channel', text="B").src_channel_id = blue_id
            row.operator('paint.vcm_isolate_channel', text="A").src_channel_id = alpha_id


# Menu functions for drawing sub-panels
def draw_brush_settings(context, layout, obj, settings, mode='STANDARD', pie=False):
    brush = get_paint_color_source(context)
    col = layout.column()

    if mode == 'STANDARD':
        row = col.row(align=True)
        row.prop(settings, 'brush_color_mode', expand=True)

    if mode == 'STANDARD' and not pie and settings.brush_color_mode == 'RAMP':
        ramp_node = get_vcm_color_ramp_node(context, create=False)
        if ramp_node:
            col.template_color_ramp(ramp_node, "color_ramp", expand=True)
    elif mode != 'STANDARD':
        row = col.row(align=True)
        row.prop(settings, 'brush_value_isolate', text="F", slider=True)
        row.prop(settings, 'brush_secondary_value_isolate', text="B", slider=True)
        row.separator()
        row.operator('paint.vcm_brush_colors_flip', text="", icon='FILE_REFRESH')
    elif brush is not None:
        row = col.row(align=True)
        row.prop(brush, 'color', text="")
        row.prop(brush, 'secondary_color', text="")
        row.separator()
        row.operator('paint.vcm_brush_colors_flip', text="", icon='FILE_REFRESH')


def draw_brush_tools(context, layout, obj, settings, mode='STANDARD', pie=False):
    vp = context.tool_settings.vertex_paint
    if not vp:
        return
    brush = vp.brush
    col = layout.column(align=True)
    if brush is not None:
        row = col.row(align=True)
        row.prop(brush, 'strength', text="Strength")
    row = col.row(align=True)
    row.operator('paint.vcm_edit_brush_settings', text="Mix").blend_mode = 'MIX'
    row.operator('paint.vcm_edit_brush_settings', text="Add").blend_mode = 'ADD'
    row.operator('paint.vcm_edit_brush_settings', text="Sub").blend_mode = 'SUB'
    row.operator('paint.vcm_edit_brush_settings', text="Blur").blend_mode = 'BLUR'
    if not pie:
        row = col.row(align=True)
        label = "Fill With Value" if mode != 'STANDARD' else "Fill With Color"
        row.operator('paint.vertex_color_set', text=label)




def draw_active_channel_operations(context, layout, obj, settings, mode='STANDARD', pie=False):
    if pie:
        if mode == 'STANDARD':
            return None
        row = layout.row()
        row.emboss = get_pie_emboss_type()
        row.label(text="Basic Operations")


    col = layout.column(align=True)
    if not pie:
        col.label(text="Color")
    
    # Live Fill
    row = col.row(align=True)
    row.operator('paint.vcm_live_fill', text='Fill')
    
    # Color adjustment operators
    row = col.row(align=True)
    row.operator('paint.vcm_adjust_hsv', text='HSV')
    row.operator('paint.vcm_exposure', text='Exposure')
    row.operator('paint.vcm_contrast', text='Contrast')

    col = layout.column(align=True)
    if not pie:
        col.label(text="Gradients")
    row = col.row(align=True)
    row.operator('paint.vcm_gradient', text="Linear Gradient").circular_gradient = False
    row = col.row(align=True)
    row.operator('paint.vcm_gradient', text="Circular Gradient").circular_gradient = True
    row = col.row(align=True)
    row.operator('paint.vcm_gradient_from_selection', text="Selection Gradient")


def draw_palette_settings(context, layout, obj, settings):
    ts = context.tool_settings
    if not ts.vertex_paint:
        return

    vp = ts.vertex_paint
    
    col = layout.column(align=True)
    row = col.row(align=True)
    row.template_ID(vp, "palette", new="palette.new", text="")
    
    if vp.palette:
        col.template_palette(vp, "palette", color=True)


def draw_legacy_operations(context, layout, obj, settings, mode='STANDARD'):
    if mode == 'STANDARD':
        col = layout.column(align=True)
        row = col.row()
        row.label(text="Active Channels")
        row = col.row(align=True)
        row.prop(settings, 'active_channels', expand=True)
        row = col.row(align=True)
        row.prop(settings, 'match_brush_to_active_channels')
        row = col.row(align=True)

        can_isolate = len(settings.active_channels) == 1
        iso_channel_id = 'R'
        if can_isolate:
            for channel_id in settings.active_channels:
                iso_channel_id = channel_id
                break

        row.operator('paint.vcm_isolate_channel',
            text="Isolate Active Channel").src_channel_id = iso_channel_id
        row.enabled = can_isolate

    col = layout.column(align=True)
    col.label(text="Tools")

    row = col.row(align=True)
    if mode == 'STANDARD':
        row.operator('paint.vcm_color_balance', text='Balance')
        row.operator('paint.vcm_vibrance', text='Vibrance')
    row.operator('paint.vcm_levels', text='Levels')

    row = col.row(align=True)
    row.operator('paint.vcm_fill', text='Old Fill').value = 1.0
    row.operator('paint.vcm_fill', text='Clear').value = 0.0
    row = col.row(align=True)
    if mode == 'STANDARD':
        row.operator('paint.vcm_invert', text='Invert')
    else:
        # Use built-in, as it's much faster
        row.operator('paint.vertex_color_invert', text='Invert')
    row.operator('paint.vcm_posterize', text='Posterize')
    row = col.row(align=True)
    row.operator('paint.vcm_remap', text='Remap')
    if mode == 'STANDARD':
        row.operator('paint.vcm_randomize_mesh_island_colors_per_channel', text='Islands')

    # Affect Alpha option
    if mode == 'STANDARD':
        vp = context.tool_settings.vertex_paint
        brush = vp.brush if vp else None
        if brush is not None:
            col = layout.column(align=True)
            row = col.row(align=True)
            row.prop(brush, 'use_alpha', text="Affect Alpha")


def draw_src_dst_operations(context, layout, obj, settings):
    col = layout.column(align=True)
    row = col.row()
    row.label(text="Data Transfer")

    layer_info = get_layer_info(context)
    src_type = layer_info[0]
    dst_type = layer_info[2]

    lcol_percentage = 0.8
    row = layout.row()
    split = row.split(factor=lcol_percentage, align=True)
    col = split.column(align=True)
    col.prop(settings, 'src_vcol_id', text="Src")
    split = split.split(align=True)
    col = split.column(align=True)
    col.prop(settings, 'src_channel_id', text="")
    col.enabled = src_type == type_vcol and (dst_type == type_vcol or dst_type == type_vgroup)

    row = layout.row()
    split = row.split(factor=lcol_percentage, align=True)
    col = split.column(align=True)
    col.prop(settings, 'dst_vcol_id', text="Dst")
    split = split.split(align=True)
    col = split.column(align=True)
    col.prop(settings, 'dst_channel_id', text="")
    col.enabled = dst_type == type_vcol and (src_type == type_vcol or src_type == type_vgroup)

    if src_type == type_vcol and dst_type == type_vcol:
        row = layout.row(align=True)
        row.operator('paint.vcm_copy_channel', text="Copy").swap_channels = False
        op = row.operator('paint.vcm_copy_channel', text="Swap")
        op.swap_channels = True
        op.all_channels = False

        col = layout.column(align=True)
        row = col.row()
        row.operator('paint.vcm_blend_channels', text="Blend").blend_mode = settings.channel_blend_mode
        row.prop(settings, 'channel_blend_mode', text="")

        col = layout.column(align=True)
        row = col.row(align=True)
        row.operator('paint.vcm_rgb_to_grayscale',
            text="Src RGB to luminosity")
        row = col.row(align=True)
        row.operator('paint.vcm_copy_channel', text="Src ({0}) to Dst RGB".format(
            settings.src_channel_id)).all_channels = True
    elif src_type == type_vgroup and dst_type == type_vcol:
        row = layout.row(align=True)
        row.operator('paint.vcm_weights_to_color',
            text="Weights to Dst ({0})".format(settings.dst_channel_id))
    elif src_type == type_vcol and dst_type == type_vgroup:
        row = layout.row(align=True)
        row.operator('paint.vcm_color_to_weights',
            text="Src ({0}) to Weights".format(settings.src_channel_id))
    elif src_type == type_uv and dst_type == type_vcol:
        row = layout.row(align=True)
        row.operator('paint.vcm_uvs_to_color', text="UVs to Color")
    elif src_type == type_vcol and dst_type == type_uv:
        row = layout.row(align=True)
        row.operator('paint.vcm_color_to_uvs', text="Color to UVs")
    elif src_type == type_normal and dst_type == type_vcol:
        row = layout.row(align=True)
        row.operator('paint.vcm_normals_to_color', text="Normals to Color")
    elif src_type == type_vcol and dst_type == type_normal:
        row = layout.row(align=True)
        row.operator('paint.vcm_color_to_normals', text="Color to Normals")
    else:
        # unsupported: vgroup <-> vgroup, uv <-> uv, vgroup <-> uv
        row = layout.row(align=True)
        row.label(text="Src > Dst is unsupported")


def draw_misc_operations(context, layout, obj, settings, mode='STANDARD', pie=False):
    col = layout.column(align=True)
    row = col.row()
    if pie:
        row.emboss = get_pie_emboss_type()
    row.label(text="Misc Operations")

    col = layout.column(align=True)
    if mode == 'STANDARD':
        row = col.row(align=True)
        row.operator('paint.vertex_color_hsv', text="Old Adjust HSV")
    else:
        row = col.row(align=True)
        row.operator('paint.vcm_blur_channel', text="Blur Channel Values")
    row = col.row(align=True)
    row.operator('paint.vcm_randomize_mesh_island_colors', text="Random Mesh Island Colors")
    row = col.row(align=True)
    row.operator('paint.vertex_color_brightness_contrast', text="Brightness/Contrast")
    row = col.row(align=True)
    row.operator('paint.vertex_color_dirt', text="Dirty Vertex Colors")
    row = col.row(align=True)
    row.operator('paint.vcm_ambient_occlusion', text="Ambient Occlusion")
    row = col.row(align=True)
    row.operator('paint.vcm_polyline_gradient', text="Polyline")
    row.operator('paint.vcm_polyline_3d_gradient', text="Polyline 3D")
    row = col.row(align=True)
    row.operator('paint.vcm_triangle_gradient', text="3-Point")
    row.operator('paint.vcm_shape_gradient', text="Shape / Auto")


def draw_snapping_settings(layout, settings):
    col = layout.column(align=True)
    col.prop(settings, 'grad_snap_geometry_enabled')
    row = col.row(align=True)
    row.prop(settings, 'grad_snap_targets', expand=True)
    col.separator()
    row = col.row(align=True)
    row.prop(settings, 'grad_snap_angle_enabled')
    row.prop(settings, 'grad_snap_angle_step', slider=True)

