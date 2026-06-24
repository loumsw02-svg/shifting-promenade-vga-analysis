"""Reusable analysis helpers for the Streamlit app.

CLI execution still lives in analyze.py.  This module imports the tested
functions from analyze.py and adds a small UI-friendly layer:

- prepare one selected DXF as a mask and context plan
- optionally restrict the mask with shapes drawn on the Streamlit canvas
- calculate only the metrics selected in the UI
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

try:
    from shapely.geometry import Polygon
except ImportError:  # pragma: no cover - requirements.txt installs shapely for normal use.
    Polygon = None

import analyze


METRIC_LABELS = {
    "openness": "Openness",
    "connectivity": "Connectivity",
    "isovist_area": "Isovist Area",
    "visual_depth": "Visual Depth",
    "visual_integration": "Visual Integration",
}

POINT_HEATMAP_METRICS = {
    "connectivity",
    "isovist_area",
    "visual_depth",
    "visual_integration",
}


@dataclass
class DxfArtifacts:
    """Files produced from one DXF before actual graph analysis starts."""

    dxf_path: Path
    output_prefix: str
    mask_path: Path
    context_path: Path
    width: int
    height: int


@dataclass
class UiAnalysisResult:
    """All files and table values the Streamlit UI needs after one run."""

    summary_row: dict[str, object]
    summary_csv_path: Path
    mask_path: Path
    debug_path: Path
    heatmap_paths: dict[str, Path]
    overlay_paths: dict[str, Path]


def list_dxf_files(data_dir: Path) -> list[Path]:
    """Return DXF files that can be selected in the UI."""
    if not data_dir.exists():
        return []
    return analyze.find_supported_files(data_dir)


def prepare_dxf_artifacts(
    dxf_path: Path,
    output_dir: Path,
    mask_size: int,
    wall_thickness: int,
    frame_thickness: int,
) -> DxfArtifacts:
    """Convert one DXF into a calculation mask and a context preview image."""
    output_prefix = dxf_path.stem
    ui_dir = output_dir / "ui" / output_prefix
    mask_path = ui_dir / f"{output_prefix}_mask.png"
    context_path = ui_dir / f"{output_prefix}_context_plan.png"

    plan = analyze.make_dxf_source_plan(
        source_file=dxf_path,
        output_prefix=output_prefix,
        fallback_area=False,
    )
    if not plan.slope_polygons:
        raise ValueError(f"{dxf_path.name}: ELE-2 분석 영역이 없습니다.")

    analyze.save_dxf_mask(
        dxf_path=dxf_path,
        output_path=mask_path,
        mask_size=mask_size,
        wall_thickness=wall_thickness,
        frame_thickness=frame_thickness,
        include_slope_edges=False,
        geometries=plan.geometries,
        boundary_polygons=plan.boundary_polygons,
        slope_polygons=plan.slope_polygons,
        bbox=plan.bbox,
        global_world_extent=None,
    )
    analyze.save_context_plan(
        output_path=context_path,
        geometries=plan.geometries,
        boundary_polygons=plan.boundary_polygons,
        slope_polygons=plan.slope_polygons,
        bbox=plan.bbox,
        mask_size=mask_size,
        wall_thickness=wall_thickness,
        frame_thickness=frame_thickness,
        global_world_extent=None,
    )

    with Image.open(mask_path) as image:
        width, height = image.size

    return DxfArtifacts(
        dxf_path=dxf_path,
        output_prefix=output_prefix,
        mask_path=mask_path,
        context_path=context_path,
        width=width,
        height=height,
    )


def resize_for_canvas(image: Image.Image, max_width: int = 900) -> tuple[Image.Image, float]:
    """Resize a context plan for comfortable drawing in Streamlit."""
    width, height = image.size
    if width <= max_width:
        return image.copy(), 1.0

    scale = max_width / width
    resized = image.resize((max_width, max(1, int(round(height * scale)))))
    return resized, scale


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _fit_points_to_object_box(
    points: list[tuple[float, float]], obj: dict[str, Any]
) -> list[tuple[float, float]]:
    """Map Fabric.js polygon/path coordinates into the object's bounding box."""
    if len(points) < 3:
        return []

    left = _as_float(obj.get("left"))
    top = _as_float(obj.get("top"))
    width = _as_float(obj.get("width"))
    height = _as_float(obj.get("height"))
    scale_x = _as_float(obj.get("scaleX"), 1.0)
    scale_y = _as_float(obj.get("scaleY"), 1.0)

    target_width = width * scale_x
    target_height = height * scale_y
    if target_width <= 0 or target_height <= 0:
        return points

    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    source_width = max(max_x - min_x, 1e-9)
    source_height = max(max_y - min_y, 1e-9)

    return [
        (
            left + (x - min_x) / source_width * target_width,
            top + (y - min_y) / source_height * target_height,
        )
        for x, y in points
    ]


def fabric_object_to_canvas_polygon(obj: dict[str, Any]) -> list[tuple[float, float]]:
    """Convert one drawable-canvas object into a canvas-coordinate polygon."""
    object_type = str(obj.get("type", "")).lower()
    left = _as_float(obj.get("left"))
    top = _as_float(obj.get("top"))
    scale_x = _as_float(obj.get("scaleX"), 1.0)
    scale_y = _as_float(obj.get("scaleY"), 1.0)

    if object_type == "rect":
        width = _as_float(obj.get("width")) * scale_x
        height = _as_float(obj.get("height")) * scale_y
        if width <= 0 or height <= 0:
            return []
        return [
            (left, top),
            (left + width, top),
            (left + width, top + height),
            (left, top + height),
        ]

    if object_type in {"polygon", "polyline"} and obj.get("points"):
        raw_points = [
            (_as_float(point.get("x")), _as_float(point.get("y")))
            for point in obj.get("points", [])
        ]
        return _fit_points_to_object_box(raw_points, obj)

    if object_type == "path" and obj.get("path"):
        raw_points: list[tuple[float, float]] = []
        for command in obj.get("path", []):
            if not isinstance(command, list) or len(command) < 3:
                continue
            # For M/L commands, x and y are at positions 1 and 2.
            # For curve commands, the last two numbers are the endpoint.
            if len(command) >= 3:
                raw_points.append((_as_float(command[-2]), _as_float(command[-1])))
        return _fit_points_to_object_box(raw_points, obj)

    return []


def canvas_polygon_to_image_polygon(
    points: list[tuple[float, float]],
    display_size: tuple[int, int],
    image_size: tuple[int, int],
) -> list[tuple[int, int]]:
    """Scale a drawn polygon from preview pixels back to original image pixels."""
    display_width, display_height = display_size
    image_width, image_height = image_size
    if display_width <= 0 or display_height <= 0:
        return []

    scale_x = image_width / display_width
    scale_y = image_height / display_height
    return [
        (
            int(round(max(0, min(image_width - 1, x * scale_x)))),
            int(round(max(0, min(image_height - 1, y * scale_y)))),
        )
        for x, y in points
    ]


def apply_canvas_restriction(
    base_mask_path: Path,
    canvas_objects: list[dict[str, Any]],
    display_size: tuple[int, int],
    output_path: Path,
) -> tuple[Path, int]:
    """Intersect the ELE-2 mask with user-drawn rectangle/polygon shapes."""
    base_mask = Image.open(base_mask_path).convert("L")
    image_size = base_mask.size

    if not canvas_objects:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        base_mask.save(output_path)
        return output_path, 0

    roi_mask = Image.new("L", image_size, 0)
    draw = ImageDraw.Draw(roi_mask)
    polygon_count = 0

    for obj in canvas_objects:
        canvas_points = fabric_object_to_canvas_polygon(obj)
        image_points = canvas_polygon_to_image_polygon(canvas_points, display_size, image_size)
        if len(image_points) < 3:
            continue

        if Polygon is None:
            draw.polygon(image_points, fill=255)
            polygon_count += 1
            continue

        polygon = Polygon(image_points)
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        if polygon.is_empty:
            continue

        # MultiPolygon can occur after buffer(0); draw each valid exterior.
        polygons = list(polygon.geoms) if hasattr(polygon, "geoms") else [polygon]
        for valid_polygon in polygons:
            exterior = [(int(x), int(y)) for x, y in valid_polygon.exterior.coords]
            if len(exterior) >= 3:
                draw.polygon(exterior, fill=255)
                polygon_count += 1

    if polygon_count == 0:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        base_mask.save(output_path)
        return output_path, 0

    restricted = np.minimum(np.array(base_mask), np.array(roi_mask)).astype(np.uint8)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(restricted, mode="L").save(output_path)
    return output_path, polygon_count


def _write_single_summary_csv(row: dict[str, object], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)


def run_selected_metrics(
    mask_path: Path,
    context_path: Path,
    output_dir: Path,
    output_prefix: str,
    selected_metrics: list[str],
    grid: int,
    threshold: int = 128,
) -> UiAnalysisResult:
    """Run only the metric outputs selected in the Streamlit UI."""
    selected = [metric for metric in selected_metrics if metric in METRIC_LABELS]
    if not selected:
        raise ValueError("분석 지표를 하나 이상 선택해주세요.")

    output_dir.mkdir(parents=True, exist_ok=True)
    open_mask = analyze.load_open_space_mask(mask_path, threshold)
    height, width = open_mask.shape
    total_pixels = int(open_mask.size)
    white_pixels = int(np.count_nonzero(open_mask))
    openness = white_pixels / total_pixels if total_pixels else math.nan

    points, grid_positions, grid_rows, grid_cols = analyze.sample_grid_points(open_mask, grid)
    if not points:
        raise ValueError("분석 영역 안에 grid point가 없습니다. grid 값을 줄이거나 영역을 넓혀주세요.")

    debug_path = output_dir / f"{output_prefix}_grid_points.png"
    analyze.save_grid_debug_image(open_mask, points, debug_path, context_image_path=context_path)

    heatmap_paths: dict[str, Path] = {}
    overlay_paths: dict[str, Path] = {}
    summary_row: dict[str, object] = {
        "filename": output_prefix,
        "grid": grid,
        "width": width,
        "height": height,
        "grid_points": len(points),
    }

    if "openness" in selected:
        summary_row["openness"] = openness

    graph_required = any(metric in POINT_HEATMAP_METRICS for metric in selected)
    adjacency: list[set[int]] | None = None
    edge_count = 0

    if graph_required:
        adjacency = analyze.build_visibility_graph(open_mask, points)
        edge_count = sum(len(neighbors) for neighbors in adjacency) // 2
        summary_row["visibility_edges"] = edge_count

    metric_values: dict[str, np.ndarray] = {}
    if adjacency is not None and ("connectivity" in selected or "isovist_area" in selected):
        connectivity = np.array([len(neighbors) for neighbors in adjacency], dtype=float)
        metric_values["connectivity"] = connectivity
        metric_values["isovist_area"] = (connectivity + 1) * (grid**2)

    if adjacency is not None and (
        "visual_depth" in selected or "visual_integration" in selected
    ):
        visual_depth, visual_integration, _reachable_counts = analyze.shortest_path_metrics(adjacency)
        metric_values["visual_depth"] = visual_depth
        metric_values["visual_integration"] = visual_integration

    summary_columns = {
        "connectivity": ("mean_connectivity", "max_connectivity"),
        "isovist_area": ("mean_isovist_area", "max_isovist_area"),
        "visual_depth": ("mean_visual_depth", "max_visual_depth"),
        "visual_integration": (
            "mean_visual_integration",
            "max_visual_integration",
        ),
    }

    for metric in selected:
        if metric not in POINT_HEATMAP_METRICS:
            continue
        values = metric_values[metric]
        mean_column, max_column = summary_columns[metric]
        summary_row[mean_column] = analyze.safe_mean(values)
        summary_row[max_column] = analyze.safe_max(values)

        heatmap = analyze.values_to_heatmap(values, grid_positions, grid_rows, grid_cols)
        heatmap_path = output_dir / f"{output_prefix}_{metric}_heatmap.png"
        overlay_path = output_dir / f"{output_prefix}_{metric}_overlay_plan.png"
        analyze.save_heatmap(
            heatmap,
            title=f"{output_prefix} - {METRIC_LABELS[metric]}",
            output_path=heatmap_path,
        )
        analyze.save_overlay_heatmap(
            heatmap,
            context_image_path=context_path,
            title=f"{output_prefix} - {METRIC_LABELS[metric]} overlay",
            output_path=overlay_path,
        )
        heatmap_paths[metric] = heatmap_path
        overlay_paths[metric] = overlay_path

    summary_csv_path = output_dir / f"{output_prefix}_summary.csv"
    _write_single_summary_csv(summary_row, summary_csv_path)

    return UiAnalysisResult(
        summary_row=summary_row,
        summary_csv_path=summary_csv_path,
        mask_path=mask_path,
        debug_path=debug_path,
        heatmap_paths=heatmap_paths,
        overlay_paths=overlay_paths,
    )
