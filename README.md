# 공간구문론 기반 DXF Visibility Graph 분석 프로그램

이 프로그램은 과제 제출용 **공간구문론 기반 Visibility Graph 분석 프로그램**입니다. `data` 폴더의 DXF 평면 도면을 읽고, 분석 대상 영역 안의 grid point 사이에 line-of-sight가 있는지 계산한 뒤 Visibility Graph를 만듭니다.

입력 도면은 먼저 흑백 분석 마스크로 변환됩니다. 흰색은 이동 가능 / 시야 통과 공간이고, 검정색은 벽, 구조체, 루버, 프레임처럼 시야를 차단하는 요소입니다.

분석 판단에는 DXF 객체의 색상을 사용하지 않습니다. 레이어 이름과 객체 타입, HATCH의 SOLID 여부 같은 DXF 속성을 기준으로 분석합니다.

## 분석 방식

프로그램은 계산용 마스크와 시각화용 배경을 분리합니다.

- `analysis_mask`: `ELE-2`의 HATCH 경계 또는 닫힌 polyline 내부만 흰색 분석 공간으로 사용합니다.
- `context_plan`: 전체 평면 도면선을 흰색 배경 위에 표시합니다.
- grid point와 분석값은 `ELE-2` 내부에서만 계산합니다.
- heatmap overlay는 전체 평면 위에 표시하지만, 색상은 `ELE-2` 분석 영역에만 입힙니다.

## DXF 레이어 기준

- `0_AREA`: 전체 분석 캔버스 / crop boundary
- `ELE-2`: 실제 분석 대상 슬로프 / 동선 영역. HATCH 또는 닫힌 polyline으로 면을 지정합니다.
- `ELE-1`: 벽, 구조체, 기둥 등 강한 시야 차단 요소
- `ELE-1_SOLID`: 벽, 구조체, 기둥 등의 SOLID 해치 또는 닫힌 장애물 면
- `ELE-5`: 루버, 프레임, 얇은 시야 제한선
- `CONTEXT`: 배경 도면선, 분석에는 사용하지 않고 시각화에만 표시

`0_AREA`는 결과 이미지의 기준 경계로 사용합니다. `0_AREA` 외부는 분석 계산에는 포함하지 않지만, overlay 이미지에서는 검정색으로 덮지 않습니다.

`ELE-2`의 HATCH 경계 또는 닫힌 polyline 내부만 실제 분석 공간입니다. `ELE-2` 분석 영역이 없으면 기본적으로 해당 DXF 파일은 분석하지 않고 warning을 출력합니다.

```text
{image_name}: ELE-2 닫힌 분석 영역이 없습니다. 이 파일은 분석되지 않았습니다.
```

`--fallback-area` 옵션을 사용하면 `ELE-2` 닫힌 영역이 없는 파일에서 `0_AREA` 내부를 분석 영역으로 대신 사용할 수 있습니다.

## 벽과 장애물 처리

- `ELE-1_SOLID` 레이어의 SOLID HATCH는 검정색 장애물 면으로 채웁니다.
- `ELE-1_SOLID` 레이어의 닫힌 polyline도 내부를 검정색 장애물 면으로 채웁니다.
- `ELE-1` 레이어의 SOLID HATCH도 검정색 장애물 면으로 채웁니다.
- `ELE-1` 레이어의 닫힌 polyline은 내부까지 검정색으로 채웁니다.
- `ELE-1` 레이어의 닫히지 않은 선은 `--wall-thickness` 값으로 두껍게 stroke 처리합니다.
- `ELE-5` 레이어는 `--frame-thickness` 값으로 얇게 stroke 처리합니다.
- 사선 해치, 패턴 해치, 벽돌 해치처럼 SOLID가 아닌 HATCH는 분석 장애물에서 제외합니다.

분석 정확도를 위해 벽, 구조체, 기둥처럼 실제로 면을 가진 장애물은 DXF에서 **SOLID HATCH** 또는 **닫힌 polyline**으로 정리하는 것을 권장합니다. 선만 있는 벽은 두께 옵션으로 보정되지만, 실제 벽 내부를 면으로 인식하려면 SOLID 해치가 가장 안정적입니다.

## 계산 지표

- **Openness**: 분석 마스크에서 흰색 영역이 차지하는 비율
- **Connectivity**: 각 grid point에서 직접 보이는 다른 grid point 수
- **Isovist Area**: 각 grid point에서 직접 보이는 영역 크기
- **Visual Mean Depth**: visibility graph에서 다른 점들까지의 평균 최단 단계
- **Visual Integration**: closeness centrality 방식의 시각적 통합도

## 결과 파일

결과는 `outputs` 폴더에 저장됩니다.

- `summary.csv`
- `summary_markdown.md`
- `comparison_chart.png`
- `converted_masks/{DXF이름}_mask.png`
- `context/{DXF이름}_context_plan.png`
- `debug/{DXF이름}_grid_points.png`
- `{DXF이름}_connectivity_heatmap.png`
- `{DXF이름}_isovist_area_heatmap.png`
- `{DXF이름}_visual_depth_heatmap.png`
- `{DXF이름}_visual_integration_heatmap.png`
- `{DXF이름}_connectivity_overlay_plan.png`
- `{DXF이름}_isovist_area_overlay_plan.png`
- `{DXF이름}_visual_depth_overlay_plan.png`
- `{DXF이름}_visual_integration_overlay_plan.png`

heatmap 색상은 DepthmapX처럼 낮은 값은 blue, 중간 값은 green/yellow, 높은 값은 red에 가깝게 표시합니다. colormap은 `turbo`를 사용합니다.

## 설치

처음 한 번만 필요한 패키지를 설치합니다.

```bash
pip install -r requirements.txt
```

## 실행

기본 실행:

```bash
python analyze.py --input data --output outputs --grid 80 --wall-thickness 8 --frame-thickness 4 --global-scale
```

`ELE-2` 닫힌 영역이 없는 파일에서 `0_AREA`를 대신 분석 영역으로 사용해야 하는 경우:

```bash
python analyze.py --input data --output outputs --grid 80 --wall-thickness 8 --frame-thickness 4 --global-scale --fallback-area
```

Windows에서는 `run_analysis.bat`를 더블클릭해서 실행할 수 있습니다.

## Streamlit UI 실행

터미널 명령 대신 웹 화면에서 도면을 고르고 분석하려면 Streamlit 앱을 실행합니다.

```bash
python -m streamlit run app.py
```

Windows에서는 `run_app.bat`를 더블클릭해서 실행할 수 있습니다.

UI에서는 다음 순서로 분석합니다.

1. 왼쪽 사이드바에서 `data` 폴더 안의 DXF 파일을 선택합니다.
2. grid, wall thickness, frame thickness 값을 조절합니다.
3. 분석할 지표를 체크박스로 선택합니다.
4. 기본값으로는 `ELE-2` 분석 공간 전체를 사용합니다.
5. 필요하면 Rectangle 또는 Polygon 모드로 도면 위에 직접 영역을 그립니다.
6. `Run Analysis` 버튼을 누릅니다.
7. summary table, heatmap overlay, 다운로드 버튼을 확인합니다.

사용자가 그린 rectangle 또는 polygon이 있으면, 프로그램은 `ELE-2` 분석 공간과 사용자가 그린 영역이 겹치는 부분만 분석합니다. 아무 영역도 그리지 않으면 `ELE-2` 전체를 분석합니다.

## 결과 해석 방법

- **Openness**가 높으면 분석 마스크 안에서 열린 공간의 비율이 큽니다.
- **Connectivity**가 높으면 해당 grid point에서 직접 보이는 지점이 많습니다.
- **Isovist Area**가 높으면 해당 지점에서 직접 시야가 닿는 공간 범위가 큽니다.
- **Visual Depth**가 낮으면 다른 지점까지 적은 단계로 도달합니다.
- **Visual Integration**이 높으면 전체 시각 네트워크에서 중심성이 큽니다.

Heatmap은 낮은 값을 blue, 중간 값을 green/yellow, 높은 값을 red 계열로 표시합니다. 검정색 벽/구조체 영역과 분석 대상이 아닌 영역은 heatmap 색상으로 칠하지 않습니다.

## 2D 평면 분석의 한계

이 프로그램은 2D 평면 도면을 기반으로 line-of-sight를 계산합니다. 따라서 실제 공간의 높이, 시선 높이, 난간 높이, 투명 재료, 유리, 조명, 사람의 이동 방향, 경사로의 입체적 조건은 직접 반영하지 않습니다.

도면 레이어가 정확하지 않으면 결과도 달라질 수 있습니다. 특히 벽과 구조체는 선보다 SOLID HATCH 또는 닫힌 polyline으로 정리하는 것이 좋습니다. 분석 결과는 공간 구조를 비교하고 해석하기 위한 보조 자료로 사용하고, 실제 설계 판단에는 도면 검토와 현장 조건을 함께 고려해야 합니다.

## 과제 제출 시 포함할 파일

과제 제출 시 다음 항목을 함께 제출하세요.

- `analyze.py`
- `analysis_core.py`
- `app.py`
- `requirements.txt`
- `README.md`
- `run_analysis.bat`
- `run_app.bat`
- `data` 폴더
- `outputs` 폴더
