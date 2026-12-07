"""Thin typed wrappers over Roon's four public services.

Every method sends one MOO request and either returns the response body or raises
:class:`RefusedError` with the Core's own response name. Nothing here retries: a
retry in a control path could double a "next track" request.
"""

from __future__ import annotations

from collections.abc import Mapping

from .errors import ExitCode, ProtocolError, RefusedError, RoonctlError, RoonTimeout, UnsupportedError
from .models import (
    BrowseItem,
    BrowseList,
    BrowseResponse,
    Output,
    Zone,
    parse_browse_response,
    parse_item,
    parse_items,
    parse_list,
    parse_outputs,
    parse_zones,
    require_str,
)
from .moo import ContinueHandler, MooConnection, Subscription

TRANSPORT = "com.roonlabs.transport:2"
BROWSE = "com.roonlabs.browse:1"
IMAGE = "com.roonlabs.image:1"
REGISTRY = "com.roonlabs.registry:1"
PING = "com.roonlabs.ping:1"

# Status names a Core returns instead of Success that have an obvious next step.
REFUSAL_HINTS = {
    "InvalidItemKey": (
        "item keys belong to the browse session that produced them and expire with it; "
        "re-run the browse path, use --search, or pass a path instead of a stored key"
    ),
}


def call(
    conn: MooConnection,
    name: str,
    body: object | None = None,
    *,
    timeout: float,
    on_continue: ContinueHandler | None = None,
) -> object:
    message = conn.request(name, body, timeout=timeout, on_continue=on_continue)
    if message.name != "Success":
        raise RefusedError(
            f"{name} was refused by the Core: {message.name}",
            code="core_refused",
            hint=REFUSAL_HINTS.get(message.name),
            details={"request": name, "response": message.name, "body": message.body},
        )
    return message.body


class TransportService:
    def __init__(self, conn: MooConnection, timeout: float) -> None:
        self._conn = conn
        self._timeout = timeout

    def _call(self, method: str, body: object | None = None) -> object:
        return call(self._conn, f"{TRANSPORT}/{method}", body, timeout=self._timeout)

    def get_zones(self) -> list[Zone]:
        return parse_zones(self._call("get_zones"))

    def get_outputs(self) -> list[Output]:
        return parse_outputs(self._call("get_outputs"))

    def control(self, zone_or_output_id: str, control: str) -> None:
        self._call("control", {"zone_or_output_id": zone_or_output_id, "control": control})

    def pause_all(self) -> None:
        self._call("pause_all")

    def mute_all(self, how: str) -> None:
        self._call("mute_all", {"how": how})

    def mute(self, output_id: str, how: str) -> None:
        self._call("mute", {"output_id": output_id, "how": how})

    def change_volume(self, output_id: str, how: str, value: float) -> None:
        self._call("change_volume", {"output_id": output_id, "how": how, "value": value})

    def seek(self, zone_or_output_id: str, how: str, seconds: float) -> None:
        self._call("seek", {"zone_or_output_id": zone_or_output_id, "how": how, "seconds": seconds})

    def change_settings(self, zone_or_output_id: str, settings: Mapping[str, object]) -> None:
        body: dict[str, object] = {"zone_or_output_id": zone_or_output_id}
        body.update(settings)
        self._call("change_settings", body)

    def standby(self, output_id: str, control_key: str | None = None) -> None:
        body: dict[str, object] = {"output_id": output_id}
        if control_key:
            body["control_key"] = control_key
        self._call("standby", body)

    def toggle_standby(self, output_id: str, control_key: str | None = None) -> None:
        body: dict[str, object] = {"output_id": output_id}
        if control_key:
            body["control_key"] = control_key
        self._call("toggle_standby", body)

    def convenience_switch(self, output_id: str, control_key: str | None = None) -> None:
        body: dict[str, object] = {"output_id": output_id}
        if control_key:
            body["control_key"] = control_key
        self._call("convenience_switch", body)

    def transfer(self, from_id: str, to_id: str) -> None:
        self._call("transfer_zone", {"from_zone_or_output_id": from_id, "to_zone_or_output_id": to_id})

    def group(self, output_ids: list[str]) -> None:
        self._call("group_outputs", {"output_ids": output_ids})

    def ungroup(self, output_ids: list[str]) -> None:
        self._call("ungroup_outputs", {"output_ids": output_ids})

    def play_from_here(self, zone_or_output_id: str, queue_item_id: int) -> None:
        # Roon never acknowledges play_from_here (no COMPLETE, no CONTINUE), so send
        # the frame and let the caller verify the zone with a read.
        self._conn.notify(
            f"{TRANSPORT}/play_from_here",
            {"zone_or_output_id": zone_or_output_id, "queue_item_id": queue_item_id},
        )

    def subscribe_zones(self, handler: ContinueHandler) -> Subscription:
        return self._conn.subscribe(TRANSPORT, "zones", {}, handler, timeout=self._timeout)

    def subscribe_outputs(self, handler: ContinueHandler) -> Subscription:
        return self._conn.subscribe(TRANSPORT, "outputs", {}, handler, timeout=self._timeout)

    def subscribe_queue(self, zone_or_output_id: str, max_item_count: int, handler: ContinueHandler) -> Subscription:
        return self._conn.subscribe(
            TRANSPORT,
            "queue",
            {"zone_or_output_id": zone_or_output_id, "max_item_count": max_item_count},
            handler,
            timeout=self._timeout,
        )


class BrowseService:
    """Stateful browsing: Roon keeps a per-connection stack of levels."""

    def __init__(self, conn: MooConnection, timeout: float) -> None:
        self._conn = conn
        self._timeout = timeout

    def browse(
        self,
        *,
        hierarchy: str,
        item_key: str | None = None,
        input_text: str | None = None,
        zone_or_output_id: str | None = None,
        pop_all: bool = False,
        pop_levels: int | None = None,
        refresh_list: bool = False,
        set_display_offset: int | None = None,
    ) -> BrowseResponse:
        body: dict[str, object] = {"hierarchy": hierarchy}
        if item_key is not None:
            body["item_key"] = item_key
        if input_text is not None:
            body["input"] = input_text
        if zone_or_output_id is not None:
            body["zone_or_output_id"] = zone_or_output_id
        if pop_all:
            body["pop_all"] = True
        if pop_levels is not None:
            body["pop_levels"] = pop_levels
        if refresh_list:
            body["refresh_list"] = True
        if set_display_offset is not None:
            body["set_display_offset"] = set_display_offset
        raw = call(self._conn, f"{BROWSE}/browse", body, timeout=self._timeout)
        return parse_browse_response(raw)

    def load(
        self,
        *,
        hierarchy: str,
        level: int | None = None,
        offset: int = 0,
        count: int = 100,
        set_display_offset: int | None = None,
    ) -> tuple[list[BrowseItem], BrowseList, int]:
        body: dict[str, object] = {"hierarchy": hierarchy, "offset": offset, "count": count}
        if level is not None:
            body["level"] = level
        if set_display_offset is not None:
            body["set_display_offset"] = set_display_offset
        raw = call(self._conn, f"{BROWSE}/load", body, timeout=self._timeout)
        return parse_items(raw)


def browse_error(result: Mapping[str, object]) -> str | None:
    """The message when a browse action failed, else ``None``."""
    if result.get("action") == "message" and result.get("is_error"):
        message = result.get("message")
        return message if isinstance(message, str) and message else "the Core refused this browse action"
    return None


def action_item(result: Mapping[str, object]) -> BrowseItem | None:
    raw = result.get("item")
    if raw is None:
        return None
    return parse_item(raw)


def list_of(result: Mapping[str, object]) -> BrowseList:
    return parse_list(result)


# The formats Roon returns, identified by their own bytes. ``format`` is a request:
# Roon 2.75 answers a PNG request with the original JPEG unchanged, so the reply's
# media type has to be sniffed, never assumed from the argument.
IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)


def sniff_image_type(data: bytes) -> str:
    """The media type of an image reply, read from its first bytes."""
    for signature, media_type in IMAGE_SIGNATURES:
        if data.startswith(signature):
            return media_type
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


class ImageService:
    def __init__(self, conn: MooConnection, timeout: float) -> None:
        self._conn = conn
        self._timeout = timeout

    def get_image(
        self,
        image_key: str,
        *,
        width: int | None = None,
        height: int | None = None,
        scale: str | None = None,
        image_format: str = "image/jpeg",
    ) -> bytes:
        """Fetch an image. Omitting width/height asks the Core for the original size."""
        if width is not None and not 1 <= width <= 10000:
            raise UnsupportedError("image width and height must be between 1 and 10000")
        if height is not None and not 1 <= height <= 10000:
            raise UnsupportedError("image width and height must be between 1 and 10000")
        if scale is not None and scale not in {"fit", "fill", "stretch"}:
            raise UnsupportedError("image scale must be fit, fill or stretch")
        if image_format not in {"image/jpeg", "image/png"}:
            raise UnsupportedError("image format must be image/jpeg or image/png")
        if (width is None) != (height is None):
            raise UnsupportedError("image width and height must be given together")
        if scale is not None and width is None:
            raise UnsupportedError("image scale requires a width and height")
        body: dict[str, object] = {"image_key": image_key, "format": image_format}
        if width is not None and height is not None:
            body.update({"width": width, "height": height, "scale": scale or "fit"})
        try:
            raw = call(self._conn, f"{IMAGE}/get_image", body, timeout=self._timeout)
        except RoonTimeout as exc:
            # Roon answers an unknown image_key with silence, not an error, so the
            # generic "check the Core" timeout hint would send a caller to the wrong
            # place: name the key and the likely cause instead.
            raise RoonctlError(
                "image_unavailable",
                f"the Core did not answer for image key {image_key!r} within {self._timeout:g}s",
                ExitCode.TIMEOUT,
                hint=(
                    "the key may be unknown, expired or from another Core; "
                    "`roonctl art --zone NAME` fetches the current track's artwork"
                ),
                details={"image_key": image_key, "timeout_seconds": self._timeout},
            ) from exc
        if isinstance(raw, bytes):
            return raw
        raise ProtocolError("image service returned JSON where image bytes were expected")


__all__ = [
    "BROWSE",
    "IMAGE",
    "PING",
    "REGISTRY",
    "TRANSPORT",
    "BrowseService",
    "ImageService",
    "TransportService",
    "action_item",
    "browse_error",
    "call",
    "list_of",
    "require_str",
    "sniff_image_type",
]
