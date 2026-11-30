"""Build PLC alarm text catalog from DEMO00-style offline PLC exports."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional


WP_TO_STATION = {i: f"OP{i * 10}" for i in range(1, 17)}

LV1_SLOT_TEXT = {
    1: "面板急停/系统未上电",
    2: "HMI急停",
    3: "气源不足",
}

SERVO_LV2_BASE = 16


def _parse_cylinder_cfg(xml_text: str, *, max_index: int = 96) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    cfg_start = xml_text.find('<Member Name="Cfg"')
    cfg_text = xml_text[cfg_start:] if cfg_start >= 0 else xml_text
    triplet_re = re.compile(
        r'<Member Name="StationWP"[^>]*>\s*<Subelement Path="(\d+)">\s*<StartValue>(\d+)</StartValue>\s*</Subelement>\s*</Member>\s*'
        r'<Member Name="AlarmIdHome"[^>]*>\s*<Subelement Path="\1">\s*<StartValue>(\d+)</StartValue>\s*</Subelement>\s*</Member>\s*'
        r'<Member Name="AlarmIdWork"[^>]*>\s*<Subelement Path="\1">\s*<StartValue>(\d+)</StartValue>\s*</Subelement>\s*</Member>',
        re.DOTALL,
    )
    for match in triplet_re.finditer(cfg_text):
        idx = int(match.group(1))
        if idx > max_index:
            continue
        station_wp = int(match.group(2))
        alarm_home = int(match.group(3))
        alarm_work = int(match.group(4))
        if station_wp < 1:
            continue
        station_id = WP_TO_STATION.get(station_wp, f"WP{station_wp}")
        if 1 <= alarm_home <= 32:
            rows.append(
                _alarm_row(
                    station_wp=station_wp,
                    station_id=station_id,
                    level="LV2",
                    slot=alarm_home,
                    text=f"{station_id} 气缸{idx}原位超时",
                    source="cylinder_cfg",
                    meta={"cylinder_index": idx, "kind": "home"},
                )
            )
        if 1 <= alarm_work <= 32:
            rows.append(
                _alarm_row(
                    station_wp=station_wp,
                    station_id=station_id,
                    level="LV2",
                    slot=alarm_work,
                    text=f"{station_id} 气缸{idx}动位超时",
                    source="cylinder_cfg",
                    meta={"cylinder_index": idx, "kind": "work"},
                )
            )
    return rows


def _alarm_row(
    *,
    station_wp: int,
    station_id: str,
    level: str,
    slot: int,
    text: str,
    source: str,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "key": f"WP{station_wp}.{level}.{slot}",
        "station_wp": station_wp,
        "station_id": station_id,
        "level": level,
        "slot": slot,
        "text": text,
        "plc_path": f"AlarmMain_DB.WP[{station_wp}].Alarm{level}.ID[{slot}]",
        "source": source,
        "meta": meta or {},
    }


def _lv1_standard_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for wp, station_id in WP_TO_STATION.items():
        for slot, text in LV1_SLOT_TEXT.items():
            if slot == 2 and wp != 1:
                continue
            rows.append(
                _alarm_row(
                    station_wp=wp,
                    station_id=station_id,
                    level="LV1",
                    slot=slot,
                    text=f"{station_id} {text}",
                    source="emo_standard",
                )
            )
    return rows


def _servo_rows(servo_axis_count: int = 32) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for axis in range(1, servo_axis_count + 1):
        slot = axis + SERVO_LV2_BASE
        if slot > 32:
            break
        wp = ((axis - 1) // 2) + 1
        if wp > 16:
            break
        station_id = WP_TO_STATION.get(wp, f"WP{wp}")
        rows.append(
            _alarm_row(
                station_wp=wp,
                station_id=station_id,
                level="LV2",
                slot=slot,
                text=f"{station_id} 伺服轴{axis}故障",
                source="servo_standard",
                meta={"servo_axis": axis},
            )
        )
    return rows


def build_alarm_catalog(
    plc_root: Path,
    *,
    cylinder_db_rel: str = r"程序块/200_StdLib[FC1501-FC3000]/1_LibraryCall/05_Cylinder/CylinderData_DB.xml",
    servo_axis_count: int = 32,
    extra_entries: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    plc_root = Path(plc_root)
    rel = cylinder_db_rel or r"程序块/200_StdLib[FC1501-FC3000]/1_LibraryCall/05_Cylinder/CylinderData_DB.xml"
    cyl_path = plc_root / "PLC" / rel
    if not cyl_path.is_file():
        cyl_path = plc_root / rel
    cylinder_rows: List[Dict[str, Any]] = []
    if cyl_path.is_file():
        cylinder_rows = _parse_cylinder_cfg(cyl_path.read_text(encoding="utf-8", errors="replace"))

    rows = _lv1_standard_rows() + cylinder_rows + _servo_rows(servo_axis_count)
    if extra_entries:
        rows.extend(extra_entries)

    dedup: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        dedup[row["key"]] = row
    final_rows = sorted(dedup.values(), key=lambda r: (r["station_wp"], r["level"], r["slot"]))

    by_station_level: Dict[str, Dict[int, str]] = {}
    for row in final_rows:
        bucket = by_station_level.setdefault(f"{row['station_id']}_{row['level']}", {})
        bucket[int(row["slot"])] = row["text"]

    return {
        "status": "ok",
        "source_cylinder_db": str(cyl_path) if cyl_path.is_file() else "",
        "alarm_count": len(final_rows),
        "alarms": final_rows,
        "by_station_level": by_station_level,
    }


def catalog_to_text_list_updates(
    catalog: Dict[str, Any],
    *,
    station_id: str,
    level: str = "LV2",
) -> Dict[int, str]:
    key = f"{station_id}_{level}"
    bucket = catalog.get("by_station_level", {}).get(key, {})
    return {int(k): str(v) for k, v in bucket.items()}


def write_catalog_json(catalog: Dict[str, Any], output_path: Path) -> str:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(output_path)
