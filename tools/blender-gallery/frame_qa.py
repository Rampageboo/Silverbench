"""Measure the rendered silhouette and reframe a native Blender camera."""

from __future__ import annotations

import numpy as np


def measure_alpha(alpha):
    """Return pixel-area and bounds. Array rows run bottom-to-top."""
    mask = alpha > (32 / 255)
    yy, xx = np.nonzero(mask)
    if not len(xx):
        return {"foreground": 0.0, "box": None, "box_area": 0.0}
    height, width = mask.shape
    box = [int(xx.min()) / width, int(yy.min()) / height,
           (int(xx.max()) + 1) / width, (int(yy.max()) + 1) / height]
    return {"foreground": float(mask.mean()), "box": box, "size": [width, height],
            "box_area": (box[2] - box[0]) * (box[3] - box[1])}


def issues(metrics, framing):
    box = metrics["box"]
    if box is None:
        return ["empty"]
    if framing != "full":
        return ["detail-small"] if metrics["foreground"] < 0.105 else []
    left, bottom, right, top = box
    reasons = []
    if min(left, bottom, 1 - right, 1 - top) < 0.012:
        reasons.append("edge")
    if max(abs(left + right - 1), abs(bottom + top - 1)) > 0.13:
        reasons.append("off-center")
    width, height = metrics["size"]
    if height > width and (right - left) * width > 1.12 * (top - bottom) * height:
        reasons.append("aspect")
    if max(right - left, top - bottom) < 0.70 or metrics["box_area"] < 0.235 or metrics["foreground"] < 0.070:
        reasons.append("small")
    return reasons


def read_render_alpha(path):
    import bpy
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return measure_alpha(pixels.reshape(height, width, 4)[:, :, 3])
    finally:
        bpy.data.images.remove(image)


def view_edges(scene, camera):
    points = camera.data.view_frame(scene=scene)
    x = [p.x / -p.z for p in points]
    y = [p.y / -p.z for p in points]
    return min(x), min(y), max(x), max(y)


def reframe(scene, camera, metrics, reasons):
    """Keep the camera position and view direction; change canvas, lens and shift."""
    if metrics["box"] is None:
        return False
    data = camera.data
    if "edge" in reasons:
        # The initial image only describes the part inside the frame.
        data.lens *= 0.84
        return True
    old_x0, old_y0, old_x1, old_y1 = view_edges(scene, camera)
    left, bottom, right, top = metrics["box"]
    span_x, span_y = old_x1 - old_x0, old_y1 - old_y0
    sx, sy = (right - left) * span_x, (top - bottom) * span_y
    cx = old_x0 + (left + right) * span_x / 2
    cy = old_y0 + (bottom + top) * span_y / 2
    ratio = sx / sy
    if "small" in reasons or "aspect" in reasons:
        width, height = (1216, 832) if ratio > 1.16 else (832, 1216) if ratio < 0.86 else (1024, 1024)
        scene.render.resolution_x, scene.render.resolution_y = width, height

    data.shift_x = data.shift_y = 0
    x0, y0, x1, y1 = view_edges(scene, camera)
    data.lens *= 0.84 * min((x1 - x0) / sx, (y1 - y0) / sy)
    x0, y0, x1, y1 = view_edges(scene, camera)
    base_center_x, base_center_y = (x0 + x1) / 2, (y0 + y1) / 2
    data.shift_x = data.shift_y = 1
    x0, y0, x1, y1 = view_edges(scene, camera)
    data.shift_x = (cx - base_center_x) / ((x0 + x1) / 2 - base_center_x)
    data.shift_y = (cy - base_center_y) / ((y0 + y1) / 2 - base_center_y)
    return True
