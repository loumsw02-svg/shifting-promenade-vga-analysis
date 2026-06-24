# Space Syntax Visibility Graph Summary

| filename | source_type | openness | grid_points | visibility_edges | mean_connectivity | mean_isovist_area | mean_visual_depth | mean_visual_integration |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| close.dxf | dxf | 0.4277 | 313 | 31920 | 203.9617 | 327938.6581 | 1.3587 | 0.7457 |
| open.dxf | dxf | 0.3693 | 140 | 9730 | 139.0000 | 224000.0000 | 1.0000 | 1.0000 |
| rhythm.dxf | dxf | 0.7198 | 629 | 183600 | 583.7838 | 935654.0541 | 1.0706 | 0.9414 |
| transition.dxf | dxf | 0.4941 | 183 | 13640 | 149.0710 | 240113.6612 | 1.1821 | 0.8570 |
| 평면3.dxf | dxf | 0.3064 | 1727 | 287038 | 332.4123 | 533459.6410 | 1.6728 | 0.2917 |

## Notes

- Openness는 전체 이미지에서 흰색 픽셀이 차지하는 비율입니다.
- Isovist Area는 격자 샘플링 기반 근사값이며, 단위는 px²입니다.
- Visual Mean Depth는 도달 가능한 다른 격자점까지의 평균 최단 단계입니다.
- Visual Integration은 closeness centrality 방식으로 계산한 값입니다.
- DXF는 먼저 흑백 마스크 PNG로 변환한 뒤 같은 방식으로 분석합니다.
- heatmap에서 검은 영역은 벽이거나 분석 격자점이 없는 위치입니다.