"""Space Syntax Visibility Graph Analyzer

이 스크립트는 DXF 평면 도면을 흑백 마스크 이미지로 변환한 뒤 Visibility Graph를 만들고,
공간구문론에서 자주 사용하는 시각 분석 지표를 계산합니다.

기본 실행 예시:
    python analyze.py --input data --output outputs --grid 20

전제:
    - 흰색 픽셀: 이동 가능하고 시야가 통과하는 열린 공간
    - 검정 픽셀: 벽 또는 시야를 차단하는 요소
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw
from tqdm import tqdm


plt.rcParams["font.family"] = ["Malgun Gothic", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

SUPPORTED_EXTENSIONS = {".dxf"}
DEFAULT_MASK_SIZE = 3000
DEFAULT_WALL_THICKNESS = 8
DEFAULT_FRAME_THICKNESS = 4

AREA_LAYER_NAME = "0_AREA"
WALL_LAYER_NAME = "ELE-1"
SOLID_WALL_LAYER_NAME = "ELE-1_SOLID"
FRAME_LAYER_NAME = "ELE-5"
SLOPE_LAYER_NAME = "ELE-2"
CONTEXT_LAYER_NAME = "CONTEXT"
SLOPE_POLYLINE_WARNING = "ELE-2 닫힌 분석 영역이 없습니다. 이 파일은 분석되지 않았습니다."
SLOPE_FALLBACK_WARNING = "ELE-2 닫힌 분석 영역이 없어 --fallback-area로 0_AREA 내부를 분석 영역으로 사용합니다."
IGNORED_EXACT_LAYER_NAMES: set[str] = set()
IGNORED_LAYER_KEYWORDS = (
    "TEXT",
    "TXT",
    "DIM",
    "HATCH",
    "HAT",
    "GUIDE",
    "PATH",
    "FRAME",
    "BORDER",
    "BORD",
    "TITLE",
    "LEVEL",
    "SLOPE",
    "ARROW",
    "NOTE",
    "AXIS",
    "DEFPOINTS",
)
IGNORED_ENTITY_TYPES = {
    "TEXT",
    "MTEXT",
    "DIMENSION",
    "LEADER",
    "MLEADER",
    "IMAGE",
    "WIPEOUT",
}


@dataclass
class DxfGeometry:
    """DXF 객체를 마스크로 그리기 쉽게 단순화한 선/폴리곤 자료입니다."""

    layer: str
    points: list[tuple[float, float]]
    closed: bool = False
    entity_type: str = ""


@dataclass
class DxfSourcePlan:
    """DXF 하나를 마스크로 변환하기 전에 필요한 정보를 모아둡니다."""

    source_file: Path
    output_prefix: str
    geometries: list[DxfGeometry]
    boundary_polygons: list[list[tuple[float, float]]]
    slope_polygons: list[list[tuple[float, float]]]
    bbox: tuple[float, float, float, float]


def parse_args() -> argparse.Namespace:
    """명령줄 옵션을 읽습니다."""
    parser = argparse.ArgumentParser(
        description="Convert DXF plans to black-and-white masks and analyze them with a visibility graph."
    )
    parser.add_argument(
        "--input",
        default="data",
        help="DXF 파일이 들어 있는 폴더입니다. PDF 등 다른 파일은 무시합니다. 기본값: data",
    )
    parser.add_argument(
        "--output",
        default="outputs",
        help="결과 파일을 저장할 폴더입니다. 기본값: outputs",
    )
    parser.add_argument(
        "--grid",
        type=int,
        default=20,
        help="격자 샘플링 간격(px)입니다. 값이 작을수록 정밀하지만 느립니다. 기본값: 20",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=128,
        help="흰색/검정색 판정 기준입니다. 이 값 이상이면 열린 공간으로 봅니다. 기본값: 128",
    )
    parser.add_argument(
        "--mask-size",
        type=int,
        default=DEFAULT_MASK_SIZE,
        help="DXF를 변환할 때 긴 변의 최대 픽셀 크기입니다. 기본값: 3000",
    )
    parser.add_argument(
        "--wall-thickness",
        "--obstacle-width",
        dest="wall_thickness",
        type=int,
        default=DEFAULT_WALL_THICKNESS,
        help="ELE-1 벽/구조체 선을 마스크에 그릴 때 사용할 픽셀 두께입니다. 기본값: 8",
    )
    parser.add_argument(
        "--frame-thickness",
        type=int,
        default=DEFAULT_FRAME_THICKNESS,
        help="ELE-5 프레임/루버/시야 제한선을 마스크에 그릴 때 사용할 픽셀 두께입니다. 기본값: 4",
    )
    parser.add_argument(
        "--include-slope-edges",
        action="store_true",
        help="기본적으로 무시하는 ELE-2 슬로프/동선 선을 얇은 장애물 선으로 포함합니다.",
    )
    parser.add_argument(
        "--global-scale",
        action="store_true",
        help="모든 DXF를 같은 DXF 단위당 픽셀 비율로 변환합니다.",
    )
    parser.add_argument(
        "--fallback-area",
        action="store_true",
        help="ELE-2 닫힌 분석 영역이 없을 때 0_AREA 내부를 분석 영역으로 대신 사용합니다.",
    )
    return parser.parse_args()


def load_open_space_mask(image_path: Path, threshold: int) -> np.ndarray:
    """이미지 파일을 흑백으로 읽고, 열린 공간(True) / 차단 공간(False) 마스크로 바꿉니다."""
    image = Image.open(image_path).convert("L")
    gray = np.array(image)

    # 흰색에 가까운 픽셀은 열린 공간으로 봅니다.
    # 완전한 흑백 이미지가 아니어도 threshold 기준으로 처리할 수 있습니다.
    return gray >= threshold


def layer_has_keyword(layer_name: str, keywords: tuple[str, ...]) -> bool:
    """레이어 이름에 특정 키워드가 들어 있는지 대소문자 없이 확인합니다."""
    upper_name = layer_name.upper()
    return any(keyword in upper_name for keyword in keywords)


def normalize_layer_name(layer_name: str) -> str:
    """레이어 비교를 위해 앞뒤 공백을 없애고 대문자로 통일합니다."""
    return layer_name.strip().upper()


def is_boundary_layer(layer_name: str) -> bool:
    """분석 영역 경계 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == AREA_LAYER_NAME


def is_obstacle_layer(layer_name: str) -> bool:
    """시야를 막는 ELE-1 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == WALL_LAYER_NAME


def is_solid_obstacle_layer(layer_name: str) -> bool:
    """SOLID 해치나 닫힌 장애물 면을 담는 ELE-1_SOLID 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == SOLID_WALL_LAYER_NAME


def is_frame_layer(layer_name: str) -> bool:
    """프레임, 루버, 공간 경계, 시야 제한 요소로 쓰는 ELE-5 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == FRAME_LAYER_NAME


def is_slope_layer(layer_name: str) -> bool:
    """슬로프, 이동면, 동선 표시용 ELE-2 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == SLOPE_LAYER_NAME


def is_context_layer(layer_name: str) -> bool:
    """분석에는 쓰지 않고 배경 도면선으로만 보여줄 CONTEXT 레이어인지 확인합니다."""
    return normalize_layer_name(layer_name) == CONTEXT_LAYER_NAME


def is_wall_obstacle_layer(layer_name: str) -> bool:
    """분석에서 검정 장애물로 처리할 두꺼운 벽/구조체 레이어인지 확인합니다."""
    return is_obstacle_layer(layer_name) or is_solid_obstacle_layer(layer_name)


def is_ignored_layer(layer_name: str) -> bool:
    """문자, 치수, 해치, 가이드 등 분석에서 제외할 레이어인지 확인합니다."""
    normalized_name = normalize_layer_name(layer_name)
    if normalized_name in IGNORED_EXACT_LAYER_NAMES:
        return True
    if normalized_name in {
        AREA_LAYER_NAME,
        WALL_LAYER_NAME,
        SOLID_WALL_LAYER_NAME,
        FRAME_LAYER_NAME,
        SLOPE_LAYER_NAME,
        CONTEXT_LAYER_NAME,
    }:
        return False
    return layer_has_keyword(normalized_name, IGNORED_LAYER_KEYWORDS)


def point_from_dxf(value: object) -> tuple[float, float]:
    """ezdxf의 Vec3류 좌표를 일반 (x, y) 튜플로 바꿉니다."""
    return float(value[0]), float(value[1])


def circle_points(
    center: tuple[float, float], radius: float, segments: int = 96
) -> list[tuple[float, float]]:
    """원을 폴리라인 점 목록으로 근사합니다."""
    cx, cy = center
    return [
        (
            cx + math.cos(2 * math.pi * index / segments) * radius,
            cy + math.sin(2 * math.pi * index / segments) * radius,
        )
        for index in range(segments)
    ]


def arc_points(entity: object, max_angle_step: float = 10.0) -> list[tuple[float, float]]:
    """DXF ARC 객체를 여러 점으로 근사합니다."""
    center = point_from_dxf(entity.dxf.center)
    radius = float(entity.dxf.radius)
    start_angle = float(entity.dxf.start_angle)
    end_angle = float(entity.dxf.end_angle)

    if end_angle < start_angle:
        end_angle += 360.0

    sweep = max(end_angle - start_angle, max_angle_step)
    steps = max(2, int(math.ceil(sweep / max_angle_step)) + 1)
    cx, cy = center

    points = []
    for index in range(steps):
        angle = math.radians(start_angle + (end_angle - start_angle) * index / (steps - 1))
        points.append((cx + math.cos(angle) * radius, cy + math.sin(angle) * radius))

    return points


def flatten_entity_points(entity: object) -> list[tuple[float, float]]:
    """SPLINE, ELLIPSE처럼 곡선형 객체를 가능한 경우 점 목록으로 근사합니다."""
    try:
        return [point_from_dxf(point) for point in entity.flattening(0.5)]
    except Exception:
        return []


def is_solid_hatch(entity: object) -> bool:
    """DXF HATCH 중 분석 장애물 면으로 쓸 수 있는 SOLID 해치인지 확인합니다."""
    pattern_name = str(getattr(entity.dxf, "pattern_name", "") or "").strip().upper()
    solid_fill = int(getattr(entity.dxf, "solid_fill", 0) or 0)
    return solid_fill == 1 or pattern_name == "SOLID"


def append_point_if_new(
    points: list[tuple[float, float]], point: tuple[float, float]
) -> None:
    """같은 점이 연속으로 중복되지 않도록 해치 경계점을 추가합니다."""
    if not points or point_key(points[-1]) != point_key(point):
        points.append(point)


def hatch_arc_edge_points(edge: object, max_angle_step: float = 10.0) -> list[tuple[float, float]]:
    """HATCH EdgePath 안의 arc edge를 점 목록으로 근사합니다."""
    center = point_from_dxf(edge.center)
    radius = float(edge.radius)
    start_angle = float(edge.start_angle)
    end_angle = float(edge.end_angle)
    ccw = bool(getattr(edge, "ccw", True))

    if ccw:
        if end_angle < start_angle:
            end_angle += 360.0
        sweep = end_angle - start_angle
        step_sign = 1.0
    else:
        if start_angle < end_angle:
            start_angle += 360.0
        sweep = start_angle - end_angle
        step_sign = -1.0

    steps = max(2, int(math.ceil(max(sweep, max_angle_step) / max_angle_step)) + 1)
    cx, cy = center
    points = []
    for index in range(steps):
        angle = math.radians(start_angle + step_sign * sweep * index / (steps - 1))
        points.append((cx + math.cos(angle) * radius, cy + math.sin(angle) * radius))
    return points


def hatch_edge_points(edge: object) -> list[tuple[float, float]]:
    """HATCH EdgePath의 선/곡선 edge를 polygon 경계점으로 변환합니다."""
    edge_type = type(edge).__name__.upper()

    if hasattr(edge, "start") and hasattr(edge, "end"):
        return [point_from_dxf(edge.start), point_from_dxf(edge.end)]

    if edge_type == "ARCEDGE":
        return hatch_arc_edge_points(edge)

    # 현재 예제 도면은 대부분 LineEdge이지만, ezdxf가 flattening을 제공하는
    # 곡선 edge가 들어오면 가능한 범위에서 점 목록으로 근사합니다.
    try:
        return [point_from_dxf(point) for point in edge.flattening(0.5)]
    except Exception:
        return []


def hatch_path_points(path: object) -> list[tuple[float, float]]:
    """SOLID HATCH 경계 path를 닫힌 polygon 점 목록으로 변환합니다."""
    if hasattr(path, "vertices"):
        points = [(float(vertex[0]), float(vertex[1])) for vertex in path.vertices]
    elif hasattr(path, "edges"):
        points: list[tuple[float, float]] = []
        for edge in path.edges:
            for point in hatch_edge_points(edge):
                append_point_if_new(points, point)
    else:
        points = []

    if len(points) >= 3 and point_key(points[0]) != point_key(points[-1]):
        points.append(points[0])
    return points


def hatch_geometries_from_entity(entity: object, layer: str) -> list[DxfGeometry]:
    """HATCH 경계를 분석용 polygon geometry로 변환합니다.

    ELE-2 HATCH는 분석 공간의 면 경계로 사용하고, ELE-1/ELE-1_SOLID HATCH는
    SOLID일 때만 검정 장애물 면으로 사용합니다. 판단 기준은 색상이 아니라
    레이어 이름과 DXF 객체 타입/속성입니다.
    """
    if is_slope_layer(layer):
        entity_type = "SLOPE_HATCH"
    elif is_wall_obstacle_layer(layer):
        if not is_solid_hatch(entity):
            print(
                f"Warning: {layer} 레이어의 SOLID가 아닌 HATCH는 분석 장애물에서 제외했습니다."
            )
            return []
        entity_type = "SOLID_HATCH"
    else:
        return []

    geometries: list[DxfGeometry] = []
    for path in entity.paths:
        points = hatch_path_points(path)
        unique_points = {point_key(point) for point in points}
        if len(points) >= 4 and len(unique_points) >= 3:
            geometries.append(
                DxfGeometry(
                    layer=layer,
                    points=points,
                    closed=True,
                    entity_type=entity_type,
                )
            )
    return geometries


def geometry_from_entity(
    entity: object, parent_layer: str | None = None
) -> list[DxfGeometry]:
    """DXF 엔티티 하나를 마스크에 그릴 수 있는 단순 geometry 목록으로 변환합니다."""
    entity_type = entity.dxftype()
    layer = str(parent_layer or entity.dxf.layer)

    if entity_type == "HATCH":
        if is_ignored_layer(layer):
            return []
        return hatch_geometries_from_entity(entity, layer)

    if entity_type in IGNORED_ENTITY_TYPES or is_ignored_layer(layer):
        return []

    if entity_type == "INSERT":
        geometries: list[DxfGeometry] = []
        try:
            virtual_entities = entity.virtual_entities()
        except Exception:
            return geometries

        for child in virtual_entities:
            child_layer = str(getattr(child.dxf, "layer", layer))
            effective_layer = layer if child_layer == "0" else child_layer
            geometries.extend(geometry_from_entity(child, parent_layer=effective_layer))
        return geometries

    if entity_type == "LINE":
        return [
            DxfGeometry(
                layer=layer,
                points=[point_from_dxf(entity.dxf.start), point_from_dxf(entity.dxf.end)],
                entity_type=entity_type,
            )
        ]

    if entity_type == "LWPOLYLINE":
        points = [(float(point[0]), float(point[1])) for point in entity.get_points("xy")]
        return [DxfGeometry(layer=layer, points=points, closed=bool(entity.closed), entity_type=entity_type)]

    if entity_type == "POLYLINE":
        points = [point_from_dxf(vertex.dxf.location) for vertex in entity.vertices]
        closed = bool(getattr(entity, "is_closed", False))
        return [DxfGeometry(layer=layer, points=points, closed=closed, entity_type=entity_type)]

    if entity_type == "CIRCLE":
        points = circle_points(point_from_dxf(entity.dxf.center), float(entity.dxf.radius))
        return [DxfGeometry(layer=layer, points=points, closed=True, entity_type=entity_type)]

    if entity_type == "ARC":
        return [DxfGeometry(layer=layer, points=arc_points(entity), closed=False, entity_type=entity_type)]

    if entity_type in {"SPLINE", "ELLIPSE"}:
        points = flatten_entity_points(entity)
        if points:
            return [DxfGeometry(layer=layer, points=points, closed=False, entity_type=entity_type)]
        return []

    if entity_type in {"SOLID", "TRACE", "3DFACE"}:
        points = []
        for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
            if hasattr(entity.dxf, attr):
                points.append(point_from_dxf(getattr(entity.dxf, attr)))
        return [DxfGeometry(layer=layer, points=points, closed=True, entity_type=entity_type)] if points else []

    return []


def collect_dxf_geometries(dxf_path: Path) -> list[DxfGeometry]:
    """ezdxf로 DXF를 읽고, 분석에 필요한 선형 geometry를 수집합니다."""
    try:
        import ezdxf
    except ImportError as exc:
        raise ImportError(
            "DXF 분석에는 ezdxf가 필요합니다. "
            "먼저 `pip install -r requirements.txt`를 실행해 주세요."
        ) from exc

    document = ezdxf.readfile(dxf_path)
    modelspace = document.modelspace()

    geometries: list[DxfGeometry] = []
    for entity in modelspace:
        geometries.extend(geometry_from_entity(entity))

    return [geometry for geometry in geometries if len(geometry.points) >= 2]


def geometry_bbox(geometries: list[DxfGeometry]) -> tuple[float, float, float, float]:
    """geometry 목록의 bounding box를 계산합니다."""
    xs = [point[0] for geometry in geometries for point in geometry.points]
    ys = [point[1] for geometry in geometries for point in geometry.points]

    if not xs or not ys:
        raise ValueError("DXF에서 분석 가능한 선형 객체를 찾지 못했습니다.")

    min_x = min(xs)
    min_y = min(ys)
    max_x = max(xs)
    max_y = max(ys)

    if math.isclose(min_x, max_x):
        min_x -= 0.5
        max_x += 0.5
    if math.isclose(min_y, max_y):
        min_y -= 0.5
        max_y += 0.5

    return min_x, min_y, max_x, max_y


def point_key(point: tuple[float, float], precision: int = 5) -> tuple[float, float]:
    """분리된 경계선 조각을 연결하기 위한 좌표 키입니다."""
    return round(point[0], precision), round(point[1], precision)


def build_boundary_polygons(boundary_geometries: list[DxfGeometry]) -> list[list[tuple[float, float]]]:
    """0_AREA 레이어에서 닫힌 polyline만 분석 영역 경계로 사용합니다."""
    polygons: list[list[tuple[float, float]]] = []

    for geometry in boundary_geometries:
        points = geometry.points
        if geometry.entity_type not in {"LWPOLYLINE", "POLYLINE", "SLOPE_HATCH", "SOLID_HATCH"}:
            continue
        if len(points) < 3:
            continue
        if not geometry.closed and point_key(points[0]) != point_key(points[-1]):
            continue

        polygon = points[:-1] if point_key(points[0]) == point_key(points[-1]) else points
        if len(polygon) >= 3:
            polygons.append(polygon)

    return polygons


def make_dxf_transform(
    bbox: tuple[float, float, float, float],
    mask_size: int,
    padding: int,
    global_world_extent: float | None = None,
) -> tuple[int, int, float, Callable[[tuple[float, float]], tuple[int, int]]]:
    """DXF 좌표를 이미지 픽셀 좌표로 바꾸는 변환 함수를 만듭니다."""
    min_x, min_y, max_x, max_y = bbox
    world_width = max(max_x - min_x, 1e-9)
    world_height = max(max_y - min_y, 1e-9)
    drawable_size = max(mask_size - padding * 2, 1)
    world_extent = global_world_extent or max(world_width, world_height)
    scale = drawable_size / max(world_extent, 1e-9)
    image_width = max(1, int(math.ceil(world_width * scale)) + padding * 2 + 1)
    image_height = max(1, int(math.ceil(world_height * scale)) + padding * 2 + 1)

    def to_pixel(point: tuple[float, float]) -> tuple[int, int]:
        x, y = point
        px = int(round((x - min_x) * scale)) + padding
        py = int(round((max_y - y) * scale)) + padding
        return px, py

    return image_width, image_height, scale, to_pixel


def draw_obstacle_geometry(
    draw: ImageDraw.ImageDraw,
    to_pixel: Callable[[tuple[float, float]], tuple[int, int]],
    geometry: DxfGeometry,
    thickness: int,
    fill_closed: bool = True,
) -> None:
    """장애물 geometry를 검정색으로 그립니다.

    닫힌 도형은 내부를 solid obstacle로 채워 벽/구조체 내부가 열린 공간으로
    잘못 인식되지 않게 합니다. 열린 선은 지정한 두께로 stroke 처리합니다.
    """
    pixel_points = [to_pixel(point) for point in geometry.points]
    if len(pixel_points) < 2:
        return

    is_closed_shape = geometry.closed or point_key(geometry.points[0]) == point_key(geometry.points[-1])
    if fill_closed and is_closed_shape and len(pixel_points) >= 3:
        polygon_points = (
            pixel_points[:-1]
            if point_key(geometry.points[0]) == point_key(geometry.points[-1])
            else pixel_points
        )
        draw.polygon(polygon_points, fill=0)
        draw.line(polygon_points + [polygon_points[0]], fill=0, width=thickness, joint="curve")
        return

    if geometry.closed:
        pixel_points = pixel_points + [pixel_points[0]]

    draw.line(pixel_points, fill=0, width=thickness, joint="curve")


def draw_polyline(
    draw: ImageDraw.ImageDraw,
    to_pixel: Callable[[tuple[float, float]], tuple[int, int]],
    geometry: DxfGeometry,
    color: tuple[int, ...],
    width: int,
    close_if_needed: bool = True,
) -> None:
    """context plan에 선형 geometry를 그립니다."""
    pixel_points = [to_pixel(point) for point in geometry.points]
    if len(pixel_points) < 2:
        return

    if close_if_needed and geometry.closed:
        pixel_points = pixel_points + [pixel_points[0]]

    draw.line(pixel_points, fill=color, width=width, joint="curve")


def draw_polygon_outline(
    draw: ImageDraw.ImageDraw,
    to_pixel: Callable[[tuple[float, float]], tuple[int, int]],
    polygon: list[tuple[float, float]],
    color: tuple[int, ...],
    width: int,
) -> None:
    """닫힌 영역의 외곽선을 context plan에 그립니다."""
    if len(polygon) < 3:
        return
    pixel_points = [to_pixel(point) for point in polygon]
    draw.line(pixel_points + [pixel_points[0]], fill=color, width=width, joint="curve")


def save_context_plan(
    output_path: Path,
    geometries: list[DxfGeometry],
    boundary_polygons: list[list[tuple[float, float]]],
    slope_polygons: list[list[tuple[float, float]]],
    bbox: tuple[float, float, float, float],
    mask_size: int,
    wall_thickness: int,
    frame_thickness: int,
    global_world_extent: float | None,
) -> Path:
    """전체 평면 도면선을 흰색 배경 위에 그린 context plan을 저장합니다."""
    padding = max(wall_thickness * 2, frame_thickness * 2, 8)
    image_width, image_height, _scale, to_pixel = make_dxf_transform(
        bbox, mask_size, padding, global_world_extent=global_world_extent
    )

    context = Image.new("RGB", (image_width, image_height), "white")
    draw = ImageDraw.Draw(context)

    # 먼저 기타 주요 선을 아주 옅게 깔아 전체 평면 맥락을 남깁니다.
    for geometry in geometries:
        if is_ignored_layer(geometry.layer):
            continue
        if is_boundary_layer(geometry.layer) or is_slope_layer(geometry.layer):
            continue
        if is_wall_obstacle_layer(geometry.layer) or is_frame_layer(geometry.layer):
            continue
        draw_polyline(draw, to_pixel, geometry, color=(210, 210, 210), width=1)

    # 분석 영역과 crop boundary는 외곽선으로 보여줍니다.
    for polygon in boundary_polygons:
        draw_polygon_outline(draw, to_pixel, polygon, color=(185, 185, 185), width=2)
    for polygon in slope_polygons:
        draw_polygon_outline(draw, to_pixel, polygon, color=(30, 120, 210), width=2)

    # ELE-5는 얇은 회색 시야 제한선으로, ELE-1은 검정 주요 장애물로 표시합니다.
    for geometry in geometries:
        if is_frame_layer(geometry.layer):
            draw_polyline(draw, to_pixel, geometry, color=(95, 95, 95), width=max(1, frame_thickness))

    for geometry in geometries:
        if is_wall_obstacle_layer(geometry.layer):
            pixel_points = [to_pixel(point) for point in geometry.points]
            if len(pixel_points) < 2:
                continue
            is_closed_shape = geometry.closed or point_key(geometry.points[0]) == point_key(geometry.points[-1])
            if is_closed_shape and len(pixel_points) >= 3:
                polygon_points = (
                    pixel_points[:-1]
                    if point_key(geometry.points[0]) == point_key(geometry.points[-1])
                    else pixel_points
                )
                draw.polygon(polygon_points, fill=(0, 0, 0))
                draw.line(polygon_points + [polygon_points[0]], fill=(0, 0, 0), width=wall_thickness, joint="curve")
            else:
                draw.line(pixel_points, fill=(0, 0, 0), width=wall_thickness, joint="curve")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    context.save(output_path)
    return output_path


def save_dxf_mask(
    dxf_path: Path,
    output_path: Path,
    mask_size: int,
    wall_thickness: int,
    frame_thickness: int,
    include_slope_edges: bool,
    geometries: list[DxfGeometry] | None = None,
    boundary_polygons: list[list[tuple[float, float]]] | None = None,
    slope_polygons: list[list[tuple[float, float]]] | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    global_world_extent: float | None = None,
) -> Path:
    """DXF를 흑백 마스크 PNG로 변환합니다.

    검정색: 0_AREA 바깥, ELE-2 바깥, ELE-1/ELE-5 시야 차단 요소
    흰색: ELE-2 닫힌 폴리라인 내부의 분석 대상 공간
    """
    geometries = geometries or collect_dxf_geometries(dxf_path)
    if boundary_polygons is None:
        boundary_geometries = [
            geometry for geometry in geometries if is_boundary_layer(geometry.layer)
        ]
        boundary_polygons = build_boundary_polygons(boundary_geometries)
    if slope_polygons is None:
        slope_geometries_for_area = [
            geometry for geometry in geometries if is_slope_layer(geometry.layer)
        ]
        slope_polygons = build_boundary_polygons(slope_geometries_for_area)

    if not boundary_polygons:
        raise ValueError("0_AREA 레이어의 닫힌 폴리라인이 필요합니다.")
    if not slope_polygons:
        raise ValueError("ELE-2 레이어의 닫힌 폴리라인이 필요합니다. 슬로프 분석 영역을 닫힌 폴리라인으로 만들어주세요.")

    if bbox is None:
        bbox_geometries = [
            DxfGeometry(layer=AREA_LAYER_NAME, points=polygon, closed=True, entity_type="LWPOLYLINE")
            for polygon in boundary_polygons
        ]
        bbox = geometry_bbox(bbox_geometries)

    wall_geometries = [
        geometry for geometry in geometries if is_wall_obstacle_layer(geometry.layer)
    ]
    frame_geometries = [
        geometry for geometry in geometries if is_frame_layer(geometry.layer)
    ]
    slope_edge_geometries = [
        geometry for geometry in geometries if is_slope_layer(geometry.layer)
    ] if include_slope_edges else []

    padding = max(wall_thickness * 2, frame_thickness * 2, 8)
    image_width, image_height, _scale, to_pixel = make_dxf_transform(
        bbox, mask_size, padding, global_world_extent=global_world_extent
    )

    area_mask = Image.new("L", (image_width, image_height), 0)
    area_draw = ImageDraw.Draw(area_mask)
    slope_mask = Image.new("L", (image_width, image_height), 0)
    slope_draw = ImageDraw.Draw(slope_mask)

    # 0_AREA는 crop boundary이고, ELE-2 닫힌 영역만 실제 분석 대상입니다.
    for polygon in boundary_polygons:
        area_draw.polygon([to_pixel(point) for point in polygon], fill=255)
    for polygon in slope_polygons:
        slope_draw.polygon([to_pixel(point) for point in polygon], fill=255)

    mask_array = np.minimum(np.array(area_mask), np.array(slope_mask)).astype(np.uint8)
    mask = Image.fromarray(mask_array, mode="L")
    draw = ImageDraw.Draw(mask)

    for geometry in wall_geometries:
        draw_obstacle_geometry(draw, to_pixel, geometry, wall_thickness, fill_closed=True)

    for geometry in frame_geometries:
        draw_obstacle_geometry(draw, to_pixel, geometry, frame_thickness, fill_closed=False)

    for geometry in slope_edge_geometries:
        draw_obstacle_geometry(draw, to_pixel, geometry, frame_thickness, fill_closed=False)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    mask.save(output_path)
    return output_path


def make_grid_coordinates(size: int, grid: int) -> list[int]:
    """이미지 한 축에 대해 격자 대표 좌표를 만듭니다.

    예를 들어 grid=20이면 0~19px 영역은 10px 지점으로 대표합니다.
    이렇게 하면 격자점이 셀의 한쪽 모서리에 몰리지 않고 중앙을 대표합니다.
    """
    coords = [min(start + grid // 2, size - 1) for start in range(0, size, grid)]
    if not coords:
        coords = [0]
    return coords


def sample_grid_points(
    open_mask: np.ndarray, grid: int
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], int, int]:
    """열린 공간 위에 있는 격자점만 골라냅니다.

    반환값:
        points:
            실제 이미지 좌표 목록입니다. 각 원소는 (y, x)입니다.
        grid_positions:
            heatmap에 다시 배치하기 위한 격자 행/열 위치입니다.
        grid_rows, grid_cols:
            heatmap 배열의 크기입니다.
    """
    height, width = open_mask.shape
    ys = make_grid_coordinates(height, grid)
    xs = make_grid_coordinates(width, grid)

    points: list[tuple[int, int]] = []
    grid_positions: list[tuple[int, int]] = []

    for row, y in enumerate(ys):
        for col, x in enumerate(xs):
            # 벽 위에 찍힌 격자점은 Visibility Graph의 노드로 쓰지 않습니다.
            if open_mask[y, x]:
                points.append((y, x))
                grid_positions.append((row, col))

    return points, grid_positions, len(ys), len(xs)


def iter_line_pixels(y0: int, x0: int, y1: int, x1: int) -> Iterable[tuple[int, int]]:
    """두 점 사이의 픽셀 좌표를 Bresenham 방식으로 순서대로 생성합니다.

    두 격자점 사이에 검정 픽셀이 하나라도 있으면 시야가 막힌 것으로 봅니다.
    Bresenham 알고리즘은 픽셀 격자 위에서 직선을 빠르게 훑는 고전적인 방법입니다.
    """
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy

    y = y0
    x = x0

    while True:
        yield y, x
        if y == y1 and x == x1:
            break

        error2 = 2 * err
        if error2 > -dy:
            err -= dy
            x += sx
        if error2 < dx:
            err += dx
            y += sy


def has_line_of_sight(
    open_mask: np.ndarray, point_a: tuple[int, int], point_b: tuple[int, int]
) -> bool:
    """두 격자점 사이가 직접 보이는지 확인합니다."""
    y0, x0 = point_a
    y1, x1 = point_b

    for y, x in iter_line_pixels(y0, x0, y1, x1):
        # 직선 경로 위의 픽셀 중 하나라도 검정이면 벽에 막힌 것입니다.
        if not open_mask[y, x]:
            return False

    return True


def build_visibility_graph(
    open_mask: np.ndarray, points: list[tuple[int, int]]
) -> list[set[int]]:
    """모든 격자점 쌍을 검사해 Visibility Graph를 만듭니다.

    adjacency[i]는 i번 격자점에서 직접 보이는 다른 격자점 번호들의 집합입니다.
    """
    node_count = len(points)
    adjacency = [set() for _ in range(node_count)]

    pair_count = node_count * (node_count - 1) // 2
    progress = tqdm(total=pair_count, desc="visibility pairs", unit="pair")

    for i in range(node_count):
        for j in range(i + 1, node_count):
            if has_line_of_sight(open_mask, points[i], points[j]):
                adjacency[i].add(j)
                adjacency[j].add(i)
            progress.update(1)

    progress.close()
    return adjacency


def shortest_path_metrics(
    adjacency: list[set[int]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """그래프 최단 경로를 이용해 Visual Mean Depth와 Visual Integration을 계산합니다.

    Visual Mean Depth:
        한 격자점에서 다른 격자점들까지 가는 데 필요한 평균 최단 단계 수입니다.

    Visual Integration:
        closeness centrality와 같은 방식입니다.
        값이 클수록 다른 지점들에 적은 단계로 도달하기 쉬운 지점입니다.
    """
    node_count = len(adjacency)
    mean_depth = np.full(node_count, np.nan, dtype=float)
    integration = np.zeros(node_count, dtype=float)
    reachable_counts = np.zeros(node_count, dtype=int)

    for start in tqdm(range(node_count), desc="shortest paths", unit="node"):
        distances = bfs_distances(adjacency, start)

        # 자기 자신까지의 거리는 0이므로 평균 깊이 계산에서는 제외합니다.
        distance_sum = sum(distance for node, distance in distances.items() if node != start)
        reachable_other_count = len(distances) - 1
        reachable_counts[start] = reachable_other_count

        if reachable_other_count == 0 or distance_sum == 0:
            # 완전히 고립된 점은 평균 깊이를 정의하기 어렵고 통합도도 0으로 둡니다.
            continue

        mean_depth[start] = distance_sum / reachable_other_count

        # NetworkX closeness_centrality와 같은 보정 방식을 사용합니다.
        # 연결되지 않은 그래프에서 일부 점만 도달 가능한 경우 값이 과하게 커지지 않게 합니다.
        closeness = reachable_other_count / distance_sum
        if node_count > 1:
            closeness *= reachable_other_count / (node_count - 1)
        integration[start] = closeness

    return mean_depth, integration, reachable_counts


def bfs_distances(adjacency: list[set[int]], start: int) -> dict[int, int]:
    """한 시작점에서 각 노드까지의 최단 단계 수를 BFS로 계산합니다."""
    distances = {start: 0}
    queue: deque[int] = deque([start])

    while queue:
        current = queue.popleft()
        next_distance = distances[current] + 1

        for neighbor in adjacency[current]:
            if neighbor not in distances:
                distances[neighbor] = next_distance
                queue.append(neighbor)

    return distances


def values_to_heatmap(
    values: np.ndarray,
    grid_positions: list[tuple[int, int]],
    grid_rows: int,
    grid_cols: int,
) -> np.ndarray:
    """노드별 지표 값을 2차원 heatmap 배열로 되돌립니다."""
    heatmap = np.full((grid_rows, grid_cols), np.nan, dtype=float)

    for value, (row, col) in zip(values, grid_positions):
        heatmap[row, col] = value

    return heatmap


def save_heatmap(
    heatmap: np.ndarray,
    title: str,
    output_path: Path,
    cmap_name: str = "turbo",
) -> None:
    """지표 배열을 heatmap PNG로 저장합니다."""
    fig, ax = plt.subplots(figsize=(8, 7), dpi=160)

    cmap = plt.get_cmap(cmap_name).copy()
    cmap.set_bad(color="black")

    valid_values = heatmap[np.isfinite(heatmap)]
    if valid_values.size == 0:
        ax.text(0.5, 0.5, "No valid grid points", ha="center", va="center")
        ax.set_axis_off()
    else:
        image = ax.imshow(heatmap, cmap=cmap, interpolation="nearest")
        fig.colorbar(image, ax=ax, fraction=0.046, pad=0.04)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.set_title(title)

    fig.tight_layout()
    fig.savefig(output_path)
    plt.close(fig)


def context_line_layer(context_image: Image.Image) -> np.ndarray:
    """흰 배경을 투명하게 만들고 도면선만 다시 얹을 수 있는 RGBA 배열을 만듭니다."""
    rgb = np.array(context_image.convert("RGB"))
    line_alpha = (np.abs(rgb.astype(int) - 255).sum(axis=2) > 24).astype(np.uint8) * 255
    rgba = np.dstack([rgb, line_alpha])
    return rgba


def save_overlay_heatmap(
    heatmap: np.ndarray,
    context_image_path: Path,
    title: str,
    output_path: Path,
    cmap_name: str = "turbo",
) -> None:
    """전체 평면 context plan 위에 heatmap을 overlay해서 저장합니다."""
    context = Image.open(context_image_path).convert("RGB")
    width, height = context.size

    fig, ax = plt.subplots(figsize=(8, 7), dpi=160)
    ax.imshow(context)

    cmap = plt.get_cmap(cmap_name).copy()
    cmap.set_bad(alpha=0)
    masked_heatmap = np.ma.masked_invalid(heatmap)

    valid_values = heatmap[np.isfinite(heatmap)]
    if valid_values.size:
        image = ax.imshow(
            masked_heatmap,
            cmap=cmap,
            interpolation="nearest",
            alpha=0.68,
            extent=(0, width, height, 0),
        )
        fig.colorbar(image, ax=ax, fraction=0.046, pad=0.04)

    # Heatmap 위에 도면선을 다시 올려 평면 맥락이 묻히지 않게 합니다.
    ax.imshow(context_line_layer(context))
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_title(title)
    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)


def safe_mean(values: np.ndarray) -> float:
    """NaN을 제외한 평균입니다. 값이 없으면 NaN을 반환합니다."""
    valid_values = values[np.isfinite(values)]
    if valid_values.size == 0:
        return math.nan
    return float(np.mean(valid_values))


def safe_max(values: np.ndarray) -> float:
    """NaN을 제외한 최댓값입니다. 값이 없으면 NaN을 반환합니다."""
    valid_values = values[np.isfinite(values)]
    if valid_values.size == 0:
        return math.nan
    return float(np.max(valid_values))


def save_grid_debug_image(
    open_mask: np.ndarray,
    points: list[tuple[int, int]],
    output_path: Path,
    context_image_path: Path | None = None,
) -> None:
    """분석에 사용된 grid point 위치를 확인할 수 있는 debug 이미지를 저장합니다."""
    if context_image_path is not None and context_image_path.exists():
        mask_image = Image.open(context_image_path).convert("RGB")
    else:
        mask_image = Image.fromarray(np.where(open_mask, 255, 0).astype(np.uint8)).convert("RGB")
    draw = ImageDraw.Draw(mask_image)
    height, width = open_mask.shape
    radius = max(2, min(6, max(width, height) // 500))

    for y, x in points:
        draw.ellipse(
            [x - radius, y - radius, x + radius, y + radius],
            fill=(255, 0, 0),
            outline=(255, 255, 255),
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    mask_image.save(output_path)


def analyze_image(
    image_path: Path,
    output_dir: Path,
    grid: int,
    threshold: int,
    source_name: str | None = None,
    source_type: str | None = None,
    output_prefix: str | None = None,
    converted_image: Path | None = None,
    debug_image: Path | None = None,
    context_image: Path | None = None,
) -> dict[str, object]:
    """이미지 하나를 분석하고 heatmap들을 저장합니다."""
    display_name = source_name or image_path.name
    heatmap_prefix = output_prefix or image_path.stem
    print(f"\nAnalyzing {display_name}")

    open_mask = load_open_space_mask(image_path, threshold)
    height, width = open_mask.shape
    total_pixels = int(open_mask.size)
    white_pixels = int(np.count_nonzero(open_mask))

    # 1. Openness: 전체 픽셀 중 열린 공간 픽셀의 비율입니다.
    openness = white_pixels / total_pixels if total_pixels else math.nan

    points, grid_positions, grid_rows, grid_cols = sample_grid_points(open_mask, grid)
    if not points:
        raise ValueError(f"{image_path.name}: 열린 공간 위에 놓인 격자점이 없습니다.")
    if debug_image is not None:
        save_grid_debug_image(open_mask, points, debug_image, context_image_path=context_image)

    adjacency = build_visibility_graph(open_mask, points)

    # 3. Connectivity: 각 격자점에서 직접 보이는 다른 격자점 수입니다.
    connectivity = np.array([len(neighbors) for neighbors in adjacency], dtype=float)

    # 2. Isovist Area: 직접 보이는 격자 셀 수를 면적으로 환산한 근사값입니다.
    # 자기 자신이 놓인 셀도 보이는 영역에 포함하므로 +1을 합니다.
    isovist_area = (connectivity + 1) * (grid**2)

    # 4, 5. Visibility Graph 위의 최단 경로 기반 지표입니다.
    visual_depth, visual_integration, reachable_counts = shortest_path_metrics(adjacency)

    metric_maps = {
        "connectivity": connectivity,
        "isovist_area": isovist_area,
        "visual_depth": visual_depth,
        "visual_integration": visual_integration,
    }

    for metric_name, values in metric_maps.items():
        heatmap = values_to_heatmap(values, grid_positions, grid_rows, grid_cols)
        heatmap_path = output_dir / f"{heatmap_prefix}_{metric_name}_heatmap.png"
        save_heatmap(
            heatmap,
            title=f"{heatmap_prefix} - {metric_name}",
            output_path=heatmap_path,
        )
        if context_image is not None and context_image.exists():
            overlay_path = output_dir / f"{heatmap_prefix}_{metric_name}_overlay_plan.png"
            save_overlay_heatmap(
                heatmap,
                context_image_path=context_image,
                title=f"{heatmap_prefix} - {metric_name} overlay",
                output_path=overlay_path,
            )

    edge_count = sum(len(neighbors) for neighbors in adjacency) // 2

    return {
        "filename": display_name,
        "source_type": source_type or image_path.suffix.lower().lstrip("."),
        "analysis_image": str(image_path),
        "converted_mask": str(converted_image or ""),
        "width": width,
        "height": height,
        "grid": grid,
        "threshold": threshold,
        "total_pixels": total_pixels,
        "white_pixels": white_pixels,
        "openness": openness,
        "grid_points": len(points),
        "visibility_edges": edge_count,
        "mean_connectivity": safe_mean(connectivity),
        "max_connectivity": safe_max(connectivity),
        "mean_isovist_area": safe_mean(isovist_area),
        "max_isovist_area": safe_max(isovist_area),
        "mean_visual_depth": safe_mean(visual_depth),
        "max_visual_depth": safe_max(visual_depth),
        "mean_visual_integration": safe_mean(visual_integration),
        "max_visual_integration": safe_max(visual_integration),
        "mean_reachable_points": safe_mean(reachable_counts.astype(float)),
        "max_reachable_points": safe_max(reachable_counts.astype(float)),
    }


def write_summary_csv(rows: list[dict[str, object]], output_path: Path) -> None:
    """요약 결과를 CSV로 저장합니다."""
    if not rows:
        return

    with output_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def format_number(value: object) -> str:
    """Markdown 표에서 숫자를 읽기 좋게 표시합니다."""
    if isinstance(value, float):
        if math.isnan(value):
            return "N/A"
        return f"{value:.4f}"
    return str(value)


def write_summary_markdown(rows: list[dict[str, object]], output_path: Path) -> None:
    """요약 결과를 Markdown 표로 저장합니다."""
    columns = [
        "filename",
        "source_type",
        "openness",
        "grid_points",
        "visibility_edges",
        "mean_connectivity",
        "mean_isovist_area",
        "mean_visual_depth",
        "mean_visual_integration",
    ]

    lines = [
        "# Space Syntax Visibility Graph Summary",
        "",
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join(["---"] * len(columns)) + " |",
    ]

    for row in rows:
        lines.append("| " + " | ".join(format_number(row[column]) for column in columns) + " |")

    lines.extend(
        [
            "",
            "## Notes",
            "",
            "- Openness는 전체 이미지에서 흰색 픽셀이 차지하는 비율입니다.",
            "- Isovist Area는 격자 샘플링 기반 근사값이며, 단위는 px²입니다.",
            "- Visual Mean Depth는 도달 가능한 다른 격자점까지의 평균 최단 단계입니다.",
            "- Visual Integration은 closeness centrality 방식으로 계산한 값입니다.",
            "- DXF는 먼저 흑백 마스크 PNG로 변환한 뒤 같은 방식으로 분석합니다.",
            "- heatmap에서 검은 영역은 벽이거나 분석 격자점이 없는 위치입니다.",
        ]
    )

    output_path.write_text("\n".join(lines), encoding="utf-8")


def save_comparison_chart(rows: list[dict[str, object]], output_path: Path) -> None:
    """여러 이미지의 대표 지표를 비교하는 차트를 저장합니다."""
    if not rows:
        return

    filenames = [Path(str(row["filename"])).stem for row in rows]
    metrics = [
        ("openness", "Openness"),
        ("mean_connectivity", "Mean Connectivity"),
        ("mean_isovist_area", "Mean Isovist Area"),
        ("mean_visual_depth", "Mean Visual Depth"),
        ("mean_visual_integration", "Mean Visual Integration"),
    ]

    fig, axes = plt.subplots(3, 2, figsize=(12, 12), dpi=160)
    axes = axes.ravel()

    for ax, (column, title) in zip(axes, metrics):
        values = [float(row[column]) if row[column] == row[column] else 0.0 for row in rows]
        ax.bar(filenames, values, color="#4C78A8")
        ax.set_title(title)
        ax.tick_params(axis="x", rotation=35)
        ax.grid(axis="y", alpha=0.25)

    # 여섯 번째 칸은 필요 없으므로 비웁니다.
    axes[-1].set_axis_off()

    fig.suptitle("Space Syntax Metric Comparison", fontsize=16)
    fig.tight_layout()
    fig.savefig(output_path)
    plt.close(fig)


def find_supported_files(input_dir: Path) -> list[Path]:
    """입력 폴더에서 DXF 파일만 이름순으로 찾습니다."""
    return sorted(
        (
            path
            for path in input_dir.iterdir()
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
        ),
        key=lambda path: path.name.lower(),
    )


def make_output_prefixes(source_files: list[Path]) -> dict[Path, str]:
    """heatmap 파일명이 겹치지 않도록 파일별 접두어를 만듭니다.

    보통은 파일명에서 확장자를 뺀 이름을 그대로 씁니다.
    같은 이름의 DXF 파일이 여러 폴더에서 들어오는 경우에는 확장자를 덧붙입니다.
    """
    stem_counts: dict[str, int] = {}
    for source_file in source_files:
        stem_key = source_file.stem.lower()
        stem_counts[stem_key] = stem_counts.get(stem_key, 0) + 1

    prefixes: dict[Path, str] = {}
    for source_file in source_files:
        stem_key = source_file.stem.lower()
        if stem_counts[stem_key] == 1:
            prefixes[source_file] = source_file.stem
        else:
            extension = source_file.suffix.lower().lstrip(".")
            prefixes[source_file] = f"{source_file.stem}_{extension}"

    return prefixes


def cleanup_previous_outputs(output_dir: Path, prefixes: list[str]) -> None:
    """이번 입력 DXF들과 관련된 이전 생성물을 지워 stale 결과가 섞이지 않게 합니다."""
    for filename in ("summary.csv", "summary_markdown.md", "comparison_chart.png"):
        path = output_dir / filename
        if path.exists():
            path.unlink()

    metric_names = ("connectivity", "isovist_area", "visual_depth", "visual_integration")
    for prefix in prefixes:
        for metric_name in metric_names:
            heatmap_path = output_dir / f"{prefix}_{metric_name}_heatmap.png"
            if heatmap_path.exists():
                heatmap_path.unlink()
            overlay_path = output_dir / f"{prefix}_{metric_name}_overlay_plan.png"
            if overlay_path.exists():
                overlay_path.unlink()

        mask_path = output_dir / "converted_masks" / f"{prefix}_mask.png"
        if mask_path.exists():
            mask_path.unlink()

        debug_path = output_dir / "debug" / f"{prefix}_grid_points.png"
        if debug_path.exists():
            debug_path.unlink()

        context_path = output_dir / "context" / f"{prefix}_context_plan.png"
        if context_path.exists():
            context_path.unlink()


def make_boundary_bbox(boundary_polygons: list[list[tuple[float, float]]]) -> tuple[float, float, float, float]:
    """0_AREA 폴리곤들의 bounding box를 계산합니다."""
    bbox_geometries = [
        DxfGeometry(layer=AREA_LAYER_NAME, points=polygon, closed=True, entity_type="LWPOLYLINE")
        for polygon in boundary_polygons
    ]
    return geometry_bbox(bbox_geometries)


def make_dxf_source_plan(source_file: Path, output_prefix: str, fallback_area: bool) -> DxfSourcePlan:
    """DXF를 읽고 0_AREA 경계와 ELE-2 분석 영역을 확인합니다."""
    geometries = collect_dxf_geometries(source_file)
    boundary_geometries = [
        geometry for geometry in geometries if is_boundary_layer(geometry.layer)
    ]
    boundary_polygons = build_boundary_polygons(boundary_geometries)
    slope_geometries = [
        geometry for geometry in geometries if is_slope_layer(geometry.layer)
    ]
    slope_polygons = build_boundary_polygons(slope_geometries)

    if not boundary_polygons:
        raise ValueError("0_AREA 레이어의 닫힌 폴리라인이 필요합니다.")
    if not slope_polygons:
        if fallback_area:
            print(f"Warning: {source_file.name}: {SLOPE_FALLBACK_WARNING}")
            slope_polygons = boundary_polygons
        else:
            print(f"Warning: {source_file.name}: {SLOPE_POLYLINE_WARNING}")

    return DxfSourcePlan(
        source_file=source_file,
        output_prefix=output_prefix,
        geometries=geometries,
        boundary_polygons=boundary_polygons,
        slope_polygons=slope_polygons,
        bbox=make_boundary_bbox(boundary_polygons),
    )


def global_world_extent_from_plans(plans: list[DxfSourcePlan]) -> float:
    """전체 DXF 중 가장 긴 0_AREA 변 길이를 구합니다."""
    extents = []
    for plan in plans:
        min_x, min_y, max_x, max_y = plan.bbox
        extents.append(max(max_x - min_x, max_y - min_y))
    return max(extents) if extents else 0.0


def prepare_analysis_sources(
    input_dir: Path,
    output_dir: Path,
    mask_size: int,
    wall_thickness: int,
    frame_thickness: int,
    include_slope_edges: bool,
    use_global_scale: bool,
    fallback_area: bool,
) -> list[dict[str, object]]:
    """입력 파일을 분석용 이미지로 준비합니다.

    DXF 파일은 먼저 흑백 마스크 PNG로 변환한 뒤 기존 이미지 분석 흐름에 넣습니다.
    PDF 등 다른 파일은 find_supported_files 단계에서 분석 대상에 포함하지 않습니다.
    """
    source_files = find_supported_files(input_dir)
    prefixes = make_output_prefixes(source_files)
    cleanup_previous_outputs(output_dir, list(prefixes.values()))
    plans = [
        make_dxf_source_plan(source_file, prefixes[source_file], fallback_area=fallback_area)
        for source_file in source_files
    ]
    analysis_plans = [plan for plan in plans if plan.slope_polygons]
    if plans and not analysis_plans:
        raise ValueError(SLOPE_POLYLINE_WARNING)

    global_world_extent = global_world_extent_from_plans(analysis_plans) if use_global_scale else None
    converted_dir = output_dir / "converted_masks"
    context_dir = output_dir / "context"
    analysis_sources: list[dict[str, object]] = []

    for plan in analysis_plans:
        suffix = plan.source_file.suffix.lower()
        output_prefix = plan.output_prefix
        converted_image = converted_dir / f"{output_prefix}_mask.png"
        context_image = context_dir / f"{output_prefix}_context_plan.png"
        analysis_image = save_dxf_mask(
            dxf_path=plan.source_file,
            output_path=converted_image,
            mask_size=mask_size,
            wall_thickness=wall_thickness,
            frame_thickness=frame_thickness,
            include_slope_edges=include_slope_edges,
            geometries=plan.geometries,
            boundary_polygons=plan.boundary_polygons,
            slope_polygons=plan.slope_polygons,
            bbox=plan.bbox,
            global_world_extent=global_world_extent,
        )
        save_context_plan(
            output_path=context_image,
            geometries=plan.geometries,
            boundary_polygons=plan.boundary_polygons,
            slope_polygons=plan.slope_polygons,
            bbox=plan.bbox,
            mask_size=mask_size,
            wall_thickness=wall_thickness,
            frame_thickness=frame_thickness,
            global_world_extent=global_world_extent,
        )

        analysis_sources.append(
            {
                "source_file": plan.source_file,
                "analysis_image": analysis_image,
                "context_image": context_image,
                "source_type": suffix.lstrip("."),
                "output_prefix": output_prefix,
                "converted_image": converted_image,
            }
        )

    return analysis_sources


def main() -> None:
    args = parse_args()

    if args.grid <= 0:
        raise ValueError("--grid 값은 1 이상이어야 합니다.")
    if not 0 <= args.threshold <= 255:
        raise ValueError("--threshold 값은 0~255 사이여야 합니다.")
    if args.mask_size < 100:
        raise ValueError("--mask-size 값은 100 이상이어야 합니다.")
    if args.wall_thickness <= 0:
        raise ValueError("--wall-thickness 값은 1 이상이어야 합니다.")
    if args.frame_thickness <= 0:
        raise ValueError("--frame-thickness 값은 1 이상이어야 합니다.")

    input_dir = Path(args.input)
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not input_dir.exists():
        raise FileNotFoundError(f"입력 폴더가 없습니다: {input_dir}")

    analysis_sources = prepare_analysis_sources(
        input_dir=input_dir,
        output_dir=output_dir,
        mask_size=args.mask_size,
        wall_thickness=args.wall_thickness,
        frame_thickness=args.frame_thickness,
        include_slope_edges=args.include_slope_edges,
        use_global_scale=args.global_scale,
        fallback_area=args.fallback_area,
    )
    if not analysis_sources:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise FileNotFoundError(f"입력 폴더에 분석 가능한 파일({supported})이 없습니다: {input_dir}")

    summary_rows: list[dict[str, object]] = []
    for source in analysis_sources:
        summary_rows.append(
            analyze_image(
                image_path=source["analysis_image"],
                output_dir=output_dir,
                grid=args.grid,
                threshold=args.threshold,
                source_name=source["source_file"].name,
                source_type=source["source_type"],
                output_prefix=source["output_prefix"],
                converted_image=source["converted_image"],
                debug_image=output_dir / "debug" / f"{source['output_prefix']}_grid_points.png",
                context_image=source["context_image"],
            )
        )

    write_summary_csv(summary_rows, output_dir / "summary.csv")
    write_summary_markdown(summary_rows, output_dir / "summary_markdown.md")
    save_comparison_chart(summary_rows, output_dir / "comparison_chart.png")

    print(f"\nDone. Results saved to: {output_dir.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
