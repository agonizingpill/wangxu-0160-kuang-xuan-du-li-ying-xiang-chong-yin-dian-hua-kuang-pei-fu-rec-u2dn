# 请求字段和参照关系

- `finished-print` 读取 order_ref, actual_width_mm, actual_height_mm, coated_surface, measure_station，关联 无外部记录。示例请求 `{"ref": "print-coast", "order_ref": "CST-082", "actual_width_mm": 200, "actual_height_mm": 300, "coated_surface": "lustre", "measure_station": "尾台尺规"}`。
- `keep-zone` 读取 left_bp, top_bp, right_bp, bottom_bp, subject，关联 print_runs。示例请求 `{"ref": "zone-coast", "left_bp": 1500, "top_bp": 2000, "right_bp": 8500, "bottom_bp": 8500, "subject": "两人和右下日期", "print_runs": "print-coast"}`。
- `frame-profile` 读取 sku, visible_width_mm, visible_height_mm, bed_width_mm, bed_height_mm, finish, allow_turn, price_cents，关联 无外部记录。示例请求 `{"ref": "profile-timber", "sku": "TIMBER-2030", "visible_width_mm": 192, "visible_height_mm": 282, "bed_width_mm": 198, "bed_height_mm": 292, "finish": "oak", "allow_turn": true, "price_cents": 11900}`。
- `frame-stock` 读取 lot_sku, bin_code, counted, damaged, on_sale，关联 frames。示例请求 `{"ref": "stock-timber", "lot_sku": "TIMBER-2030", "bin_code": "B-02", "counted": 3, "damaged": 1, "on_sale": true, "frames": "profile-timber"}`。
- `fitting-brief` 读取 margin_mm, mat_limit_mm, crop_limit_bp, copies, allow_rotation，关联 protect_zones。示例请求 `{"ref": "fit-coast", "margin_mm": 5, "mat_limit_mm": 20, "crop_limit_bp": 1300, "copies": 1, "allow_rotation": true, "protect_zones": "zone-coast"}`。
- `recommend-frame-fit` 给客单摆一对样框。`order_ref` 加 `fitting` 处理单张；`order_refs`（字符串或对象数组）或 `count` 一次处理一批。带 `choice` 时等同于 `record-sample-choice`；只带 `finish` 时仍返回旧的全量配幅列表。响应字段 `question` 为 `color` 或 `price`，`pair` 是两只框的 `profile/sku/finish/price_cents/quoted_price_cents`。
- `record-sample-choice` 读取 `order_ref` 和 `choice`（框号或 SKU），只接受当时摆上台的款，报价取摆台时冻结的价格；重复回话幂等。
- `inspect-sample-pair` / `list-sample-pair` 按客单号读回摆台记录、报价和最后选择。

