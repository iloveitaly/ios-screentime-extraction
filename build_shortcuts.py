#!/usr/bin/env python3
"""Generate and sign self-contained Daily + 28d Backfill Screen Time JSONL Shortcuts."""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
OBJ = "\ufffc"


def token_string(parts: list[str | dict]) -> dict:
    chars: list[str] = []
    attachments: dict[str, dict] = {}
    pos = 0
    for part in parts:
        if isinstance(part, str):
            chars.append(part)
            pos += len(part)
        else:
            attachments[f"{{{pos}, 1}}"] = part
            chars.append(OBJ)
            pos += 1
    return {
        "WFSerializationType": "WFTextTokenString",
        "Value": {
            "attachmentsByRange": attachments,
            "string": "".join(chars),
        },
    }


def token_attachment(val: dict) -> dict:
    return {"WFSerializationType": "WFTextTokenAttachment", "Value": val}


def action_output(uuid: str, output_name: str, aggrandizements: list[dict] | None = None) -> dict:
    d: dict = {"OutputName": output_name, "OutputUUID": uuid, "Type": "ActionOutput"}
    if aggrandizements:
        d["Aggrandizements"] = aggrandizements
    return d


def var_ref(name: str, aggrandizements: list[dict] | None = None) -> dict:
    d: dict = {"Type": "Variable", "VariableName": name}
    if aggrandizements:
        d["Aggrandizements"] = aggrandizements
    return d


def current_date() -> dict:
    return {"Type": "CurrentDate"}


def link_prop(prop_id: str) -> dict:
    return {
        "PropertyName": prop_id,
        "PropertyUserInfo": {
            "WFLinkEntityContentPropertyUserInfoPropertyIdentifier": prop_id,
        },
        "Type": "WFPropertyVariableAggrandizement",
    }


def unit_minutes() -> dict:
    return {
        "Type": "WFUnitVariableAggrandizement",
        "WFMeasurementUnitType": "Duration",
        "WFUnitSymbol": "min",
    }


def dict_item(key: str, value_parts: list[str | dict], item_type: int = 0) -> dict:
    return {
        "WFItemType": item_type,
        "WFKey": token_string([key]),
        "WFValue": token_string(value_parts),
    }


def cond_has_any_value(group_id: str, attachment_val: dict) -> dict:
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group_id,
            "WFCondition": 100,
            "WFControlFlowMode": 0,
            "WFInput": {
                "Type": "Variable",
                "Variable": token_attachment(attachment_val),
            },
        },
    }


def cond_end(group_id: str, uuid: str) -> dict:
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group_id,
            "UUID": uuid,
            "WFControlFlowMode": 2,
        },
    }


def wrap_shortcut(actions: list[dict]) -> dict:
    return {
        "WFQuickActionSurfaces": [],
        "WFWorkflowActions": actions,
        "WFWorkflowClientVersion": "4030.0.2",
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {
            "WFWorkflowIconGlyphNumber": 61440,
            "WFWorkflowIconStartColor": -12365313,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [
            "WFAppContentItem",
            "WFDateContentItem",
            "WFGenericFileContentItem",
            "WFStringContentItem",
        ],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowTypes": [],
    }


def build_daily_body(
    prefix: str,
    fmt_date_uuid: str,
    repeat_item_name: str,
) -> list[dict]:
    """Actions from Start/End Date through Save File for a single Formatted Date."""
    u_start = f"{prefix}000005-1111-4000-8000-000000000005"
    u_end = f"{prefix}000006-1111-4000-8000-000000000006"
    u_act = f"{prefix}000007-1111-4000-8000-000000000007"
    g_if = f"{prefix}200001-2222-4000-8000-000000000001"
    u_if_end = f"{prefix}200002-2222-4000-8000-000000000002"
    g_each = f"{prefix}300001-3333-4000-8000-000000000001"
    u_round = f"{prefix}000008-1111-4000-8000-000000000008"
    u_dict = f"{prefix}000009-1111-4000-8000-000000000009"
    u_repl = f"{prefix}000010-1111-4000-8000-000000000010"
    u_each_end = f"{prefix}000011-1111-4000-8000-000000000011"
    u_comb = f"{prefix}000012-1111-4000-8000-000000000012"
    u_save = f"{prefix}000013-1111-4000-8000-000000000013"

    fmt_out = action_output(fmt_date_uuid, "Formatted Date")

    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.date",
            "WFWorkflowActionParameters": {
                "UUID": u_start,
                "WFDateActionDate": token_string([fmt_out, " 00:00:00"]),
                "WFDateActionMode": "Specified Date",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.date",
            "WFWorkflowActionParameters": {
                "UUID": u_end,
                "WFDateActionDate": token_string([fmt_out, " 23:59:59"]),
                "WFDateActionMode": "Specified Date",
            },
        },
        {
            "WFWorkflowActionIdentifier": "com.apple.intelligenceplatform.IntelligencePlatform.IntelligencePlatformDataActionsAppIntentsExtension.CalculateAppUsageIntent",
            "WFWorkflowActionParameters": {
                "UUID": u_act,
                "activityType": "all",
                "during": "inBetween",
                "startTime": token_string([action_output(u_start, "Date")]),
                "endTime": token_string([action_output(u_end, "Date")]),
            },
        },
        cond_has_any_value(g_if, action_output(u_act, "Activity")),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.each",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_each,
                "WFControlFlowMode": 0,
                "WFInput": token_attachment(action_output(u_act, "Activity")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.round",
            "WFWorkflowActionParameters": {
                "UUID": u_round,
                "WFInput": token_attachment(
                    var_ref(repeat_item_name, [link_prop("totalDuration"), unit_minutes()])
                ),
                "WFRoundTo": "Hundredths",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dictionary",
            "WFWorkflowActionParameters": {
                "UUID": u_dict,
                "WFItems": {
                    "WFSerializationType": "WFDictionaryFieldValue",
                    "Value": {
                        "WFDictionaryFieldValueItems": [
                            dict_item("date", [fmt_out], 0),
                            dict_item("app", [var_ref(repeat_item_name, [link_prop("app")])], 0),
                            dict_item("website", [var_ref(repeat_item_name, [link_prop("url")])], 0),
                            dict_item("description", [var_ref(repeat_item_name, [link_prop("description")])], 0),
                            dict_item("minutes", [action_output(u_round, "Rounded Number")], 3),
                        ]
                    },
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.replace",
            "WFWorkflowActionParameters": {
                "UUID": u_repl,
                "WFInput": token_string([action_output(u_dict, "Dictionary")]),
                "WFReplaceTextFind": r"\r?\n\s*",
                "WFReplaceTextRegularExpression": True,
                "WFReplaceTextReplace": "",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.each",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_each,
                "UUID": u_each_end,
                "WFControlFlowMode": 2,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.combine",
            "WFWorkflowActionParameters": {
                "UUID": u_comb,
                "WFTextSeparator": "New Lines",
                "text": token_attachment(action_output(u_each_end, "Repeat Results")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.documentpicker.save",
            "WFWorkflowActionParameters": {
                "UUID": u_save,
                "WFAskWhereToSave": False,
                "WFFileDestinationPath": token_string(["ScreenTime/", fmt_out, ".jsonl"]),
                "WFInput": token_attachment(action_output(u_comb, "Combined Text")),
                "WFSaveFileOverwrite": True,
            },
        },
        cond_end(g_if, u_if_end),
    ]


def build_daily_logger() -> dict:
    """AppUsageDailyLogger-JSONL: yesterday's apps + websites (depth 1 -> Repeat Item)."""
    u_adj = "C1000003-1111-4000-8000-000000000003"
    u_fmt = "C1000004-1111-4000-8000-000000000004"

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.adjustdate",
            "WFWorkflowActionParameters": {
                "UUID": u_adj,
                "WFAdjustOperation": "Subtract",
                "WFDate": token_string([current_date()]),
                "WFDuration": {
                    "WFSerializationType": "WFQuantityFieldValue",
                    "Value": {"Magnitude": "1", "Unit": "days"},
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.format.date",
            "WFWorkflowActionParameters": {
                "UUID": u_fmt,
                "WFDate": token_string([action_output(u_adj, "Adjusted Date")]),
                "WFDateFormat": "yyyy-MM-dd",
                "WFDateFormatStyle": "Custom",
            },
        },
        *build_daily_body("C1", u_fmt, "Repeat Item"),
    ]
    return wrap_shortcut(actions)


def build_backfill_28d(days: int = 28) -> dict:
    """AppUsageBackfill-28d-JSONL: self-contained 28-day apps + websites (depth 2 -> Repeat Item 2)."""
    g_days = "E1000001-1111-4000-8000-000000000001"
    u_days_end = "E1000002-1111-4000-8000-000000000002"
    u_adj = "E1000003-1111-4000-8000-000000000003"
    u_fmt = "E1000004-1111-4000-8000-000000000004"

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_days,
                "WFControlFlowMode": 0,
                "WFRepeatCount": days,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.adjustdate",
            "WFWorkflowActionParameters": {
                "UUID": u_adj,
                "WFAdjustOperation": "Subtract",
                "WFDate": token_string([current_date()]),
                "WFDuration": {
                    "WFSerializationType": "WFQuantityFieldValue",
                    "Value": {"Magnitude": var_ref("Repeat Index"), "Unit": "days"},
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.format.date",
            "WFWorkflowActionParameters": {
                "UUID": u_fmt,
                "WFDate": token_string([action_output(u_adj, "Adjusted Date")]),
                "WFDateFormat": "yyyy-MM-dd",
                "WFDateFormatStyle": "Custom",
            },
        },
        *build_daily_body("E1", u_fmt, "Repeat Item 2"),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_days,
                "UUID": u_days_end,
                "WFControlFlowMode": 2,
            },
        },
    ]
    return wrap_shortcut(actions)


def write_and_sign(name: str, data: dict) -> None:
    xml_path = OUT_DIR / f"{name}.xml"
    unsigned_path = OUT_DIR / f"{name}-unsigned.shortcut"
    signed_path = OUT_DIR / f"{name}.shortcut"

    with open(xml_path, "wb") as fh:
        plistlib.dump(data, fh, fmt=plistlib.FMT_XML, sort_keys=True)
    with open(unsigned_path, "wb") as fh:
        plistlib.dump(data, fh, fmt=plistlib.FMT_BINARY, sort_keys=True)

    subprocess.run(["plutil", "-lint", str(xml_path)], check=True)
    subprocess.run(["plutil", "-lint", str(unsigned_path)], check=True)
    subprocess.run(
        [
            "shortcuts",
            "sign",
            "--mode",
            "anyone",
            "--input",
            str(unsigned_path),
            "--output",
            str(signed_path),
        ],
        check=True,
    )
    print(f"OK: {signed_path} ({os.path.getsize(signed_path)} bytes)")


def main() -> None:
    write_and_sign("ScreenTimeLogger", build_daily_logger())
    write_and_sign("ScreenTimeBackfill-28d", build_backfill_28d(28))


if __name__ == "__main__":
    main()
