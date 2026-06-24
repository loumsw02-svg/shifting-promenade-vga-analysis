"""Streamlit UI for the DXF Visibility Graph analyzer."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st
from PIL import Image

from analysis_core import (
    METRIC_LABELS,
    apply_canvas_restriction,
    list_dxf_files,
    prepare_dxf_artifacts,
    resize_for_canvas,
    run_selected_metrics,
)

try:
    from streamlit_drawable_canvas import st_canvas
except ImportError:  # pragma: no cover - Streamlit shows this to the user.
    st_canvas = None


DATA_DIR = Path("data")
OUTPUT_DIR = Path("outputs")
UI_MASK_SIZE = 3000


st.set_page_config(
    page_title="DXF Visibility Graph Analyzer",
    layout="wide",
)


@st.cache_data(show_spinner=False)
def prepare_preview_cached(
    dxf_path_text: str,
    output_dir_text: str,
    mask_size: int,
    wall_thickness: int,
    frame_thickness: int,
    modified_time: float,
) -> dict[str, object]:
    """Cache DXF-to-image conversion while options stay the same."""
    _ = modified_time
    artifacts = prepare_dxf_artifacts(
        dxf_path=Path(dxf_path_text),
        output_dir=Path(output_dir_text),
        mask_size=mask_size,
        wall_thickness=wall_thickness,
        frame_thickness=frame_thickness,
    )
    return {
        "dxf_path": str(artifacts.dxf_path),
        "output_prefix": artifacts.output_prefix,
        "mask_path": str(artifacts.mask_path),
        "context_path": str(artifacts.context_path),
        "width": artifacts.width,
        "height": artifacts.height,
    }


def selected_metric_ids() -> list[str]:
    """Read metric checkboxes from the sidebar."""
    selected: list[str] = []
    for metric_id, label in METRIC_LABELS.items():
        default = metric_id in {
            "openness",
            "connectivity",
            "isovist_area",
            "visual_depth",
            "visual_integration",
        }
        if st.sidebar.checkbox(label, value=default):
            selected.append(metric_id)
    return selected


def read_file_bytes(path: Path) -> bytes:
    with path.open("rb") as file:
        return file.read()


st.title("DXF Visibility Graph Analyzer")
st.caption("ELE-2 분석 공간 위에서 grid point 간 line-of-sight를 계산합니다.")

if st_canvas is None:
    st.error(
        "streamlit-drawable-canvas가 설치되어 있지 않습니다. "
        "`pip install -r requirements.txt` 실행 후 다시 열어주세요."
    )
    st.stop()

dxf_files = list_dxf_files(DATA_DIR)
if not dxf_files:
    st.warning("data 폴더에서 DXF 파일을 찾지 못했습니다.")
    st.stop()

st.sidebar.header("도면 선택")
selected_name = st.sidebar.selectbox("DXF 파일", [path.name for path in dxf_files])
selected_dxf = next(path for path in dxf_files if path.name == selected_name)

st.sidebar.header("분석 설정")
grid = st.sidebar.slider(
    "Grid 간격",
    min_value=20,
    max_value=120,
    value=50,
    step=10,
    help="값이 작을수록 더 촘촘하고 정밀하지만 계산 시간이 길어집니다.",
)
st.sidebar.info("grid가 작을수록 정밀하지만 느립니다.")

wall_thickness = st.sidebar.slider(
    "Wall thickness",
    min_value=1,
    max_value=30,
    value=8,
    step=1,
)
frame_thickness = st.sidebar.slider(
    "Frame thickness",
    min_value=1,
    max_value=20,
    value=4,
    step=1,
)

st.sidebar.header("분석 지표")
metrics = selected_metric_ids()

st.sidebar.header("분석 영역 제한")
drawing_choice = st.sidebar.radio(
    "직접 지정",
    ["기본 ELE-2 영역", "Rectangle", "Polygon"],
    help="그린 영역이 있으면 ELE-2 분석 공간과 교차되는 부분만 분석합니다.",
)

try:
    artifacts = prepare_preview_cached(
        str(selected_dxf),
        str(OUTPUT_DIR),
        UI_MASK_SIZE,
        wall_thickness,
        frame_thickness,
        selected_dxf.stat().st_mtime,
    )
except Exception as exc:
    st.error(str(exc))
    st.stop()

context_path = Path(str(artifacts["context_path"]))
mask_path = Path(str(artifacts["mask_path"]))
output_prefix = str(artifacts["output_prefix"])

context_image = Image.open(context_path).convert("RGB")
canvas_image, display_scale = resize_for_canvas(context_image, max_width=900)
display_width, display_height = canvas_image.size

left_col, right_col = st.columns([2, 1])

with left_col:
    st.subheader("Context Plan / 분석 영역 지정")
    st.caption("배경 도면은 시각화용이며, 분석 판단은 레이어 이름과 객체 타입을 기준으로 합니다.")

    canvas_objects: list[dict[str, object]] = []
    if drawing_choice == "기본 ELE-2 영역":
        st.image(canvas_image, caption="기본 ELE-2 분석 영역을 사용합니다.")
    else:
        drawing_mode = "rect" if drawing_choice == "Rectangle" else "polygon"
        canvas_result = st_canvas(
            fill_color="rgba(255, 80, 30, 0.20)",
            stroke_width=3,
            stroke_color="#ff4b30",
            background_image=canvas_image,
            update_streamlit=True,
            height=display_height,
            width=display_width,
            drawing_mode=drawing_mode,
            key=f"canvas_{selected_name}_{wall_thickness}_{frame_thickness}_{drawing_mode}",
        )
        if canvas_result.json_data is not None:
            canvas_objects = canvas_result.json_data.get("objects", [])
        st.caption("영역을 여러 개 그리면 그 영역들의 합집합 안에서만 분석합니다.")

with right_col:
    st.subheader("현재 선택")
    st.write(f"**DXF**: {selected_name}")
    st.write(f"**Grid**: {grid}px")
    st.write(f"**Wall thickness**: {wall_thickness}px")
    st.write(f"**Frame thickness**: {frame_thickness}px")
    st.write(f"**선택 지표**: {', '.join(METRIC_LABELS[m] for m in metrics) if metrics else '없음'}")
    st.write(f"**직접 지정 영역 수**: {len(canvas_objects)}")

run_clicked = st.button("Run Analysis", type="primary", use_container_width=True)

if run_clicked:
    if not metrics:
        st.warning("분석 지표를 하나 이상 선택해주세요.")
        st.stop()

    run_dir = OUTPUT_DIR / "streamlit_results" / output_prefix
    restricted_mask_path = run_dir / f"{output_prefix}_selected_mask.png"

    with st.spinner("분석 영역 마스크를 준비하는 중입니다..."):
        used_mask_path, restriction_count = apply_canvas_restriction(
            base_mask_path=mask_path,
            canvas_objects=canvas_objects,
            display_size=(display_width, display_height),
            output_path=restricted_mask_path,
        )

    with st.spinner("Visibility Graph를 계산하는 중입니다..."):
        result = run_selected_metrics(
            mask_path=used_mask_path,
            context_path=context_path,
            output_dir=run_dir,
            output_prefix=output_prefix,
            selected_metrics=metrics,
            grid=grid,
            threshold=128,
        )

    st.success("분석이 완료되었습니다.")
    if restriction_count:
        st.caption(f"사용자 지정 영역 {restriction_count}개와 ELE-2 분석 공간의 교차 영역을 분석했습니다.")
    else:
        st.caption("사용자 지정 영역 없이 ELE-2 분석 공간 전체를 분석했습니다.")

    st.subheader("Summary Table")
    summary_df = pd.DataFrame([result.summary_row])
    st.dataframe(summary_df, use_container_width=True)

    st.subheader("Heatmap Overlay")
    if result.overlay_paths:
        tabs = st.tabs([METRIC_LABELS[metric] for metric in result.overlay_paths])
        for tab, (metric, overlay_path) in zip(tabs, result.overlay_paths.items()):
            with tab:
                st.image(str(overlay_path), caption=METRIC_LABELS[metric], use_container_width=True)
                heatmap_path = result.heatmap_paths[metric]
                heatmap_col, overlay_col = st.columns(2)
                with heatmap_col:
                    st.download_button(
                        label=f"{METRIC_LABELS[metric]} heatmap PNG 다운로드",
                        data=read_file_bytes(heatmap_path),
                        file_name=heatmap_path.name,
                        mime="image/png",
                        key=f"download_heatmap_{metric}",
                    )
                with overlay_col:
                    st.download_button(
                        label=f"{METRIC_LABELS[metric]} overlay PNG 다운로드",
                        data=read_file_bytes(overlay_path),
                        file_name=overlay_path.name,
                        mime="image/png",
                        key=f"download_overlay_{metric}",
                    )
    else:
        st.info("Openness는 전체 비율 지표라 별도의 point heatmap은 생성하지 않습니다.")

    st.subheader("Downloads")
    download_col1, download_col2, download_col3 = st.columns(3)
    with download_col1:
        st.download_button(
            "summary.csv 다운로드",
            data=read_file_bytes(result.summary_csv_path),
            file_name=result.summary_csv_path.name,
            mime="text/csv",
            key="download_summary",
        )
    with download_col2:
        st.download_button(
            "mask PNG 다운로드",
            data=read_file_bytes(result.mask_path),
            file_name=result.mask_path.name,
            mime="image/png",
            key="download_mask",
        )
    with download_col3:
        st.download_button(
            "grid debug PNG 다운로드",
            data=read_file_bytes(result.debug_path),
            file_name=result.debug_path.name,
            mime="image/png",
            key="download_debug",
        )
