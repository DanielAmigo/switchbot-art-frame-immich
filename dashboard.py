"""Generate a separate HA dashboard from registry IDs, never overwrite a dashboard."""

import json
import os
from pathlib import Path

from control import BUTTONS, FRAMES, ROOT, SELECTS, SWITCHES, ble_entity
from language import tr
from sync import setting, ws_call


def build(frames, registry):
    ids = {
        (row["platform"], row.get("unique_id")): row["entity_id"]
        for row in registry
        if not row.get("disabled_by")
    }

    def studio(n, key):
        uid = frames[n]["info"]["device_id"] + "_" + key
        found = ids.get(("artframe_studio", uid))
        if not found:
            raise RuntimeError(f"Missing entity {key} on frame {n}")
        return found

    def battery(n):
        return ble_entity(registry, frames[n]["info"]["device_id"], "battery") or studio(
            n, "battery"
        )

    def mqtt(key):
        kind = (
            "button"
            if key in BUTTONS
            else "switch"
            if key in SWITCHES
            else "select"
            if key in SELECTS
            else "sensor"
        )
        uid = ROOT + "_" + key
        return ids.get(("mqtt", uid), kind + "." + uid)

    def rows(title, keys):
        return {
            "type": "entities",
            "title": title,
            "show_header_toggle": False,
            "entities": [mqtt(k) for k in keys],
        }

    def press(key, name, icon):
        return {
            "type": "button",
            "entity": mqtt(key),
            "name": name,
            "icon": "mdi:" + icon,
            "show_state": False,
            "icon_height": "30px",
            "tap_action": {
                "action": "perform-action",
                "perform_action": "button.press",
                "target": {"entity_id": mqtt(key)},
            },
        }

    def stack(*cards):
        return {"type": "vertical-stack", "cards": list(cards)}

    def link(name, url, icon):
        action = (
            {"action": "navigate", "navigation_path": url}
            if url.startswith("/")
            else {"action": "url", "url_path": url}
        )
        return {
            "type": "button",
            "name": name,
            "icon": "mdi:" + icon,
            "icon_height": "32px",
            "tap_action": action,
        }

    def label(n):
        return os.getenv("LABEL_" + n) or tr("Frame ") + n

    def summary(n, local):
        template = tr(
            "frame_summary",
            """{% set bat = states('BATTERY') | int(-1) %}
{% set days = states('DAYS') | float(-1) %}
{% set slots = state_attr('LOCAL','free_slots') | int(-1) if has_value('LOCAL') else -1 %}
{% set paused = is_state('PAUSED','on') %}
{% if not has_value('ENABLED') %}**Coordinator unavailable**{% elif is_state('AWAY','on') %}**Away mode**{% elif paused %}**Photo pinned**{% elif is_state('ENABLED','off') %}**Rotation off**{% else %}**Next change** · {{ states('NEXT') }}{% endif %}

{% if bat < 0 %}Battery unavailable{% else %}{{ bat }} % battery{% endif %}{% if days >= 0 %} · {{ days | round(0) | int }} days remaining{% endif %}{% if slots >= 0 %} · {{ slots }} {{ 'free slot' if slots == 1 else 'free slots' }}{% endif %}
{% if 0 <= bat <= 20 or 0 <= days <= 7 %}

🪫 **Connect the charger.**
{% endif %}
{% if slots == 0 %}

**Frame full.** Free up space before sending another photo.
{% elif slots in [1,2] %}

**Storage almost full.** Check the frame album.
{% elif slots < 0 %}

Storage information unavailable over Bluetooth.
{% endif %}""",
        )
        if os.getenv("FRAME_AUTO_SPACE") == "true" and os.getenv("FRAME_DELIVERY") == "studio_ble":
            template = template.split("{% if slots == 0 %}")[0] + (
                "{% if slots == 0 %}\n\n" + tr("Automatic storage management") + "{% endif %}"
            )
        for token, value in {
            "BATTERY": battery(n),
            "DAYS": studio(n, "battery_runtime"),
            "LOCAL": local,
            "PAUSED": mqtt("pause" + n),
            "ENABLED": mqtt("enabled"),
            "AWAY": mqtt("vacation"),
            "NEXT": mqtt("next" + n),
        }.items():
            template = template.replace(token, value)
        return {"type": "markdown", "content": template}

    cards = []
    diagnostics = []
    for n in FRAMES:
        local = ble_entity(registry, frames[n]["info"]["device_id"])
        diagnostics.append(
            {
                "type": "entities",
                "title": label(n),
                "show_header_toggle": False,
                "entities": [
                    {"entity": battery(n), "name": tr("Battery")},
                    {"entity": studio(n, "battery_runtime"), "name": tr("Battery life")},
                    *([{"entity": local, "name": tr("Stored photos")}] if local else []),
                    {"entity": studio(n, "delivery_state"), "name": tr("Studio confirmation")},
                ],
            }
        )
        cards.append(
            stack(
                {
                    "type": "picture-entity",
                    "entity": studio(n, "current"),
                    "name": label(n),
                    "show_state": False,
                    "fit_mode": "contain",
                    "tap_action": {"action": "more-info"},
                },
                {
                    "type": "horizontal-stack",
                    "cards": [
                        press("prev" + n, tr("Previous"), "skip-previous"),
                        {
                            "type": "tile",
                            "entity": mqtt("pause" + n),
                            "name": tr("Pause"),
                            "tap_action": {"action": "toggle"},
                            "vertical": True,
                        },
                        press("next" + n, tr("Next"), "skip-next"),
                    ],
                },
                summary(n, local) if local else diagnostics[-1],
            )
        )
    cards.append(
        stack(
            rows(tr("Slideshow"), ["enabled", "vacation", "action"]),
            {
                "type": "markdown",
                "content": tr("**Immich album** · ")
                + "{{ states('"
                + mqtt("synced")
                + "') }} "
                + tr("photos synced")
                + " · {{ states('"
                + mqtt("result")
                + "') }}",
            },
            press("both", tr("Change both photos"), "shuffle"),
            link(tr("Choose a photo and frame in Studio"), "/artframe-studio", "image-multiple"),
            link(
                tr("Open album in Immich"),
                (os.getenv("IMMICH_PUBLIC_URL") or setting("IMMICH_URL")).rstrip("/")
                + "/albums/"
                + setting("IMMICH_ALBUM"),
                "image-plus",
            ),
        )
    )
    settings = [
        rows(tr("Rotation"), ["interval", "stagger", "priority", "fit"]),
        rows(tr("Local time"), ["start", "end"]),
        {
            "type": "entities",
            "title": tr("Orientation"),
            "show_header_toggle": False,
            "entities": [{"entity": studio(n, "orientation"), "name": label(n)} for n in FRAMES],
        },
    ]
    system = [
        *diagnostics,
        stack(
            rows(tr("Import"), ["result", "last", "due", "errors", "missing"]),
            press("sync", tr("Sync now"), "sync"),
        ),
        rows(
            tr("Album"),
            ["total", "synced", "pending", "offline", "vertical", "horizontal", "square"],
        ),
        {
            "type": "history-graph",
            "title": tr("Battery levels · 30 days"),
            "hours_to_show": 720,
            "entities": [{"entity": battery(n), "name": label(n)} for n in FRAMES],
        },
    ]
    if os.getenv("FRAME_MONITOR") == "true":
        system.insert(0, {
            "type": "markdown",
            "title": tr("Active alerts"),
            "content": (
                "{% set s = 'sensor.immich_marcos_alerts' %}"
                "{% if as_timestamp(now()) - (state_attr(s,'checked') | int(0)) > 300 %}"
                + tr("Check the monitor")
                + "{% elif states(s) | int(0) == 0 %}✓ " + tr("No active alerts")
                + "{% else %}{% for msg in state_attr(s,'messages') or [] %}"
                + "\n- {{ msg }}\n{% endfor %}{% endif %}"
            ),
        })
    return {
        "title": tr("Frames"),
        "views": [
            {"title": t, "path": p, "icon": "mdi:" + i, "cards": c}
            for t, p, i, c in [
                (tr("Frames"), "marcos", "image-multiple", cards),
                (tr("Settings"), "ajustes", "tune", settings),
                (tr("System"), "sistema", "server", system),
            ]
        ],
    }


async def generate(client, ha, frames, install=False):
    registry = await ws_call(client, ha, "config/entity_registry/list")
    config = build(frames, registry)
    path = Path("/state/marcos.json")
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False))
    print("Dashboard saved to state/marcos.json")
    if install:
        url = "dashboard-marcos"
        existing = await ws_call(client, ha, "lovelace/dashboards/list")
        if any(d.get("url_path") == url for d in existing):
            raise RuntimeError("Dashboard already exists. Refusing to overwrite")
        await ws_call(
            client,
            ha,
            "lovelace/dashboards/create",
            url_path=url,
            title=tr("Frames"),
            icon="mdi:image-multiple",
            show_in_sidebar=False,
            require_admin=True,
        )
        await ws_call(client, ha, "lovelace/config/save", url_path=url, config=config)
        print("Private dashboard created at /dashboard-marcos/marcos")
