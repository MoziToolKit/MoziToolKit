"""Shader node group for internal greedy-meshed Atlas UV Bounds Tiling.

Greedy-merged world quads (`W x H` with `W >= 2` or `H >= 2`) emit local tiled
coordinates in `UVMap` alongside normalized `(u_min, v_min, u_size, v_size)`
sprite bounds in `mtk_uv_transform`. Unmerged 1x1 / complex faces bypass
directly to the incoming `Vector` with zero rotation or affine overhead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import bpy

from .core import add_sockets, ensure_group, finalize_group, link, node


ATLAS_UV_BOUNDS_TILING_VERSION = 2


def ensure_atlas_uv_bounds_tiling() -> bpy.types.NodeTree:
    """Create or return the lightweight MC_Atlas_UV_Bounds_Tiling node group for greedy-meshed faces.

    Expects ``UV Bounds`` = ``(u_min, v_min, u_size)`` and ``V Size`` = ``v_size`` from
    ``mtk_uv_transform``. Faces with ``u_size <= 1e-6`` (unmerged 1x1 / complex faces whose
    ``mtk_uv_transform`` is ``[1, 1, 0, 0]``) bypass directly to the incoming ``Vector``.
    """
    tree = ensure_group("MC_Atlas_UV_Bounds_Tiling", ATLAS_UV_BOUNDS_TILING_VERSION)
    if tree.nodes and tree.get("mozi_template_complete"):
        return tree

    add_sockets(tree, (
        ("Vector", "INPUT", "NodeSocketVector", None),
        ("UV Bounds", "INPUT", "NodeSocketColor", (1.0, 1.0, 0.0, 0.0)),
        ("V Size", "INPUT", "NodeSocketFloat", 0.0, 0.0, 1.0),
        ("Atlas UV", "OUTPUT", "NodeSocketVector", None),
    ))

    nodes, links = tree.nodes, tree.links
    group_in = node(nodes, "NodeGroupInput", "Group Input", location=(-900, 0))
    group_out = node(nodes, "NodeGroupOutput", "Group Output", location=(700, 0))

    sep_uv = node(nodes, "ShaderNodeSeparateXYZ", "Separate UV", location=(-680, 160))
    link(links, group_in, "Vector", sep_uv, "Vector")

    sep_bounds = node(nodes, "ShaderNodeSeparateColor", "Separate UV Bounds", location=(-680, -80))
    link(links, group_in, "UV Bounds", sep_bounds, "Color")

    wrap_u = node(nodes, "ShaderNodeMath", "Fract U", location=(-460, 220), properties={"operation": "FRACT"})
    wrap_v = node(nodes, "ShaderNodeMath", "Fract V", location=(-460, 60), properties={"operation": "FRACT"})
    link(links, sep_uv, "X", wrap_u, "Value[0]")
    link(links, sep_uv, "Y", wrap_v, "Value[0]")

    scaled_u = node(nodes, "ShaderNodeMath", "Scale U", location=(-240, 220), properties={"operation": "MULTIPLY"})
    link(links, wrap_u, "Value", scaled_u, "Value[0]")
    link(links, sep_bounds, "Blue", scaled_u, "Value[1]")

    scaled_v = node(nodes, "ShaderNodeMath", "Scale V", location=(-240, 60), properties={"operation": "MULTIPLY"})
    link(links, wrap_v, "Value", scaled_v, "Value[0]")
    link(links, group_in, "V Size", scaled_v, "Value[1]")

    tiled_u = node(nodes, "ShaderNodeMath", "Offset U", location=(-20, 220), properties={"operation": "ADD"})
    link(links, sep_bounds, "Red", tiled_u, "Value[0]")
    link(links, scaled_u, "Value", tiled_u, "Value[1]")

    tiled_v = node(nodes, "ShaderNodeMath", "Offset V", location=(-20, 60), properties={"operation": "ADD"})
    link(links, sep_bounds, "Green", tiled_v, "Value[0]")
    link(links, scaled_v, "Value", tiled_v, "Value[1]")

    comb_tiled = node(nodes, "ShaderNodeCombineXYZ", "Combine Tiled UV", location=(200, 140))
    link(links, tiled_u, "Value", comb_tiled, "X")
    link(links, tiled_v, "Value", comb_tiled, "Y")

    u_gt_zero = node(
        nodes,
        "ShaderNodeMath",
        "U Size > 0",
        location=(200, -80),
        properties={"operation": "GREATER_THAN"},
        inputs={"Value[1]": 1e-6},
    )
    link(links, sep_bounds, "Blue", u_gt_zero, "Value[0]")

    u_le_one = node(
        nodes,
        "ShaderNodeMath",
        "U Size < 1",
        location=(200, -220),
        properties={"operation": "LESS_THAN"},
        inputs={"Value[1]": 0.9999},
    )
    link(links, sep_bounds, "Blue", u_le_one, "Value[0]")

    v_gt_zero = node(
        nodes,
        "ShaderNodeMath",
        "V Size > 0",
        location=(200, -360),
        properties={"operation": "GREATER_THAN"},
        inputs={"Value[1]": 1e-6},
    )
    link(links, group_in, "V Size", v_gt_zero, "Value[0]")

    v_lt_one = node(
        nodes,
        "ShaderNodeMath",
        "V Size < 1",
        location=(200, -500),
        properties={"operation": "LESS_THAN"},
        inputs={"Value[1]": 0.9999},
    )
    link(links, group_in, "V Size", v_lt_one, "Value[0]")

    is_u_valid = node(nodes, "ShaderNodeMath", "U Size Valid", location=(340, -140), properties={"operation": "MULTIPLY"})
    link(links, u_gt_zero, "Value", is_u_valid, "Value[0]")
    link(links, u_le_one, "Value", is_u_valid, "Value[1]")

    is_v_valid = node(nodes, "ShaderNodeMath", "V Size Valid", location=(340, -420), properties={"operation": "MULTIPLY"})
    link(links, v_gt_zero, "Value", is_v_valid, "Value[0]")
    link(links, v_lt_one, "Value", is_v_valid, "Value[1]")

    is_tiled = node(nodes, "ShaderNodeMath", "Is Bounds Tiled", location=(420, -280), properties={"operation": "MULTIPLY"})
    link(links, is_u_valid, "Value", is_tiled, "Value[0]")
    link(links, is_v_valid, "Value", is_tiled, "Value[1]")

    bypass_mix = node(nodes, "ShaderNodeMix", "Bypass Untiled", location=(480, 40), properties={"data_type": "VECTOR"})
    link(links, is_tiled, "Value", bypass_mix, "Factor")
    link(links, group_in, "Vector", bypass_mix, "A[1]")
    link(links, comb_tiled, "Vector", bypass_mix, "B[1]")

    link(links, bypass_mix, "Result[1]", group_out, "Atlas UV")
    return finalize_group(tree)
