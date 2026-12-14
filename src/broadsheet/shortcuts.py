"""Generate generic Apple Shortcuts (.shortcut binary plist) for iPhone Share Sheet & macOS Quick Actions."""

from __future__ import annotations

import plistlib
import uuid
from pathlib import Path
from typing import Any

OBJ_CHAR = "\ufffc"


def _wf_token(attachment: dict[str, Any]) -> dict[str, Any]:
    return {
        "Value": {"string": OBJ_CHAR, "attachmentsByRange": {"{0, 1}": attachment}},
        "WFSerializationType": "WFTextTokenString",
    }


def _wf_text(val: str) -> dict[str, Any]:
    return {"Value": {"string": val}, "WFSerializationType": "WFTextTokenString"}


def build_taste_shortcut_bytes(
    base_url: str,
    name: str = "Save to Broadsheet",
    prompt: str = "Note or collection (optional)",
    token: str = "",
) -> bytes:
    """Build an unsigned Apple Shortcuts binary plist targeting `<base_url>/api/taste/capture`.

    Users on macOS can sign for iOS sharing with:
        shortcuts sign --mode anyone --input Broadsheet-unsigned.shortcut --output Broadsheet.shortcut
    """
    endpoint = base_url.rstrip("/") + "/api/taste/capture"
    ask_uuid = str(uuid.uuid4()).upper()
    post_uuid = str(uuid.uuid4()).upper()
    ext_input = {"Type": "ExtensionInput"}

    headers_items: list[dict[str, Any]] = [
        {"WFItemType": 0, "WFKey": _wf_text("X-Broadsheet-Client"), "WFValue": _wf_text("ios-shortcut")}
    ]
    if token:
        headers_items.append(
            {"WFItemType": 0, "WFKey": _wf_text("Authorization"), "WFValue": _wf_text(f"Bearer {token}")}
        )

    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "UUID": ask_uuid,
                "WFAskActionPrompt": prompt,
                "WFInputType": "Text",
                "WFAllowsMultilineText": False,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": post_uuid,
                "WFURL": endpoint,
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "Form",
                "ShowHeaders": True,
                "WFHTTPHeaders": {
                    "WFSerializationType": "WFDictionaryFieldValue",
                    "Value": {"WFDictionaryFieldValueItems": headers_items},
                },
                "WFFormValues": {
                    "WFSerializationType": "WFDictionaryFieldValue",
                    "Value": {
                        "WFDictionaryFieldValueItems": [
                            {
                                "WFItemType": 0,
                                "WFKey": _wf_text("note"),
                                "WFValue": _wf_token(
                                    {"Type": "ActionOutput", "OutputUUID": ask_uuid, "OutputName": "Provided Input"}
                                ),
                            },
                            {"WFItemType": 0, "WFKey": _wf_text("url"), "WFValue": _wf_token(ext_input)},
                            {
                                "WFItemType": 5,
                                "WFKey": _wf_text("file"),
                                "WFValue": {
                                    "Value": {"Value": ext_input, "WFSerializationType": "WFTextTokenAttachment"},
                                    "WFSerializationType": "WFTokenAttachmentParameterState",
                                },
                            },
                        ]
                    },
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": name,
                "WFNotificationActionBody": _wf_token(
                    {"Type": "ActionOutput", "OutputUUID": post_uuid, "OutputName": "Contents of URL"}
                ),
            },
        },
    ]

    workflow = {
        "WFWorkflowClientVersion": "2607.0.2",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 431817727, "WFWorkflowIconGlyphNumber": 59446},
        "WFWorkflowTypes": ["ActionExtension", "QuickActions"],
        "WFQuickActionSurfaces": ["Finder", "Services"],
        "WFWorkflowNoInputBehavior": {"Name": "WFWorkflowNoInputBehaviorGetClipboard", "Parameters": {}},
        "WFWorkflowInputContentItemClasses": [
            "WFURLContentItem",
            "WFSafariWebPageContentItem",
            "WFImageContentItem",
            "WFPhotoMediaContentItem",
            "WFAVAssetContentItem",
            "WFGenericFileContentItem",
            "WFStringContentItem",
            "WFRichTextContentItem",
            "WFArticleContentItem",
        ],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowImportQuestions": [],
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowActions": actions,
    }
    return plistlib.dumps(workflow, fmt=plistlib.FMT_BINARY)


def write_taste_shortcut(out_path: Path, base_url: str, name: str = "Save to Broadsheet", token: str = "") -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(build_taste_shortcut_bytes(base_url=base_url, name=name, token=token))
    return out_path
