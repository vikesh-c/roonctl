"""Album art and arbitrary image_key fetches."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from ..errors import ExitCode, NotFoundError, RoonctlError, UsageError
from ..files import atomic_write
from ..services import sniff_image_type
from . import State, emit


def _fetch(
    state: State,
    image_key: str,
    *,
    width: int | None,
    height: int | None,
    scale: str | None,
    image_format: str,
) -> bytes:
    client = state.client()
    return client.images.get_image(image_key, width=width, height=height, scale=scale, image_format=image_format)


def _resolution(
    original: bool, width: int | None, height: int | None, scale: str | None
) -> tuple[int | None, int | None, str | None]:
    """Resolve --original against explicit width/height/scale, or the 500x500 fit default."""
    if original:
        if width is not None or height is not None or scale is not None:
            raise UsageError(
                "--original cannot be combined with --width/--height/--scale",
                hint="drop the size options, or drop --original to resize",
                code="invalid_image_size",
            )
        return None, None, None
    return width if width is not None else 500, height if height is not None else 500, scale or "fit"


def _write(state: State, data: bytes, image_key: str, out: Path, requested: str) -> None:
    content_type = sniff_image_type(data)
    warnings: list[str] = []
    if content_type != requested:
        warnings.append(f"the Core returned {content_type} for a requested {requested}; the file holds {content_type}")
    if str(out) == "-":
        for warning in warnings:
            click.echo(f"roonctl: warning: {warning}", err=True)
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return
    if not out.parent.exists():
        raise NotFoundError("directory_not_found", f"directory {out.parent} does not exist", hint="create it first")
    try:
        atomic_write(out, data)
    except OSError as exc:
        raise RoonctlError(
            "image_unwritable",
            f"cannot write {out}: {exc.strerror or exc}",
            ExitCode.ERROR,
            hint="check that the folder is writable and has free space",
        ) from None
    payload: dict[str, object] = {
        "image_key": image_key,
        "path": str(out),
        "bytes": len(data),
        "content_type": content_type,
        "requested_content_type": requested,
    }
    if warnings:
        payload["warnings"] = warnings
    emit(state, payload, lambda _d: f"wrote {len(data)} bytes to {out} ({content_type})")


@click.command()
@click.option(
    "--out", type=click.Path(dir_okay=False, path_type=Path), required=True, help="Output file, or - for stdout."
)
@click.option("--width", type=click.IntRange(1, 10000), default=None, help="Width in pixels (default 500).")
@click.option("--height", type=click.IntRange(1, 10000), default=None, help="Height in pixels (default 500).")
@click.option("--scale", type=click.Choice(["fit", "fill", "stretch"]), default=None, help="Scale mode (default fit).")
@click.option("--original", is_flag=True, help="Fetch the image at its original size.")
@click.option(
    "--image-format",
    "--format",
    "image_format",
    type=click.Choice(["image/jpeg", "image/png"]),
    default="image/jpeg",
    show_default=True,
)
@click.pass_obj
def art(
    state: State,
    out: Path,
    width: int | None,
    height: int | None,
    scale: str | None,
    original: bool,
    image_format: str,
) -> None:
    """Fetch the current album art for a zone."""
    client = state.client()
    resolved, _outputs = state.zone(client)
    image_key = (resolved.zone.get("now_playing") or {}).get("image_key")
    if not image_key:
        raise NotFoundError(
            "no_art",
            f"{resolved.name} has no current image",
            hint="nothing is playing, or the track has no cover",
        )
    resolved_width, resolved_height, resolved_scale = _resolution(original, width, height, scale)
    data = _fetch(
        state,
        image_key,
        width=resolved_width,
        height=resolved_height,
        scale=resolved_scale,
        image_format=image_format,
    )
    _write(state, data, image_key, out, image_format)


@click.command(name="image")
@click.option("--key", "image_key", required=True, help="Roon image_key.")
@click.option(
    "--out", type=click.Path(dir_okay=False, path_type=Path), required=True, help="Output file, or - for stdout."
)
@click.option("--width", type=click.IntRange(1, 10000), default=None, help="Width in pixels (default 500).")
@click.option("--height", type=click.IntRange(1, 10000), default=None, help="Height in pixels (default 500).")
@click.option("--scale", type=click.Choice(["fit", "fill", "stretch"]), default=None, help="Scale mode (default fit).")
@click.option("--original", is_flag=True, help="Fetch the image at its original size.")
@click.option(
    "--image-format",
    "--format",
    "image_format",
    type=click.Choice(["image/jpeg", "image/png"]),
    default="image/jpeg",
    show_default=True,
)
@click.pass_obj
def image(
    state: State,
    image_key: str,
    out: Path,
    width: int | None,
    height: int | None,
    scale: str | None,
    original: bool,
    image_format: str,
) -> None:
    """Fetch any image_key as JPEG or PNG."""
    resolved_width, resolved_height, resolved_scale = _resolution(original, width, height, scale)
    data = _fetch(
        state,
        image_key,
        width=resolved_width,
        height=resolved_height,
        scale=resolved_scale,
        image_format=image_format,
    )
    _write(state, data, image_key, out, image_format)


from . import app  # noqa: E402

app.add_command(art)
app.add_command(image)
