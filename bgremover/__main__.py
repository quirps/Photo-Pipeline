"""Command line entry points.

    python -m bgremover serve --port 8790 --open
    python -m bgremover batch --input /photos --out /photos-removed
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    url_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{url_host}:{args.port}/"
    if args.open:
        import threading
        import webbrowser

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    print(f"[bgremover] serving {url}")
    uvicorn.run("bgremover.server:app", host=args.host, port=args.port, log_level=args.log_level)
    return 0


def _batch(args: argparse.Namespace) -> int:
    from .batch import BatchOptions, run_batch

    input_dir = Path(args.input).expanduser().resolve()
    out_dir = (
        Path(args.out).expanduser().resolve()
        if args.out
        else input_dir.parent / f"{input_dir.name}-removed"
    )
    options = BatchOptions(
        input_dir=input_dir,
        out_dir=out_dir,
        masks_dir=Path(args.masks).expanduser().resolve() if args.masks else None,
        backend=args.backend,
        fmt=args.format,
        order=args.order,
        layout=args.layout,
        limit=args.limit,
        dilate=args.dilate,
        feather=args.feather,
        overwrite=not args.no_overwrite,
    )

    def printer(event: dict) -> None:
        kind = event.get("type")
        if kind == "start":
            print(
                f"[batch] {event['total']} image(s) -> {event['out']} "
                f"(backend={event['backend']}; the first item may load the model)"
            )
        elif kind == "item_done":
            item = event["item"]
            metrics = item.get("metrics") or {}
            print(
                f"[{event['index']}/{event['total']}] {item['name']} {item['status']} "
                f"lasso={metrics.get('lasso_diff_score')} "
                f"({metrics.get('lasso_diff_level')}) eta={event.get('eta')}s"
            )
        elif kind == "done":
            summary = event["summary"]
            print(
                f"[batch] done ok={summary['ok']} warn={summary['warn']} "
                f"error={summary['error']} in {summary['elapsed_seconds']}s -> {summary['out']}"
            )

    try:
        summary = run_batch(options, printer)
    except Exception as exc:  # noqa: BLE001 - CLI reports the cause
        print(f"[batch] failed: {exc}")
        return 1
    return 0 if summary["error"] == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bgremover", description="Batch background remover")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the browser app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8790)
    serve.add_argument("--open", action="store_true", help="open the browser after start")
    serve.add_argument("--log-level", default="info")
    serve.set_defaults(func=_serve)

    batch = sub.add_parser("batch", help="remove backgrounds from a folder")
    batch.add_argument("--input", required=True)
    batch.add_argument("--out", default=None)
    batch.add_argument("--masks", default=None, help="optional folder of <stem>.png product masks")
    batch.add_argument("--backend", choices=["auto", "rembg", "grabcut"], default="auto")
    batch.add_argument("--format", choices=["png", "jpg", "same"], default="png")
    batch.add_argument("--order", choices=["natural", "name", "mtime"], default="natural")
    batch.add_argument("--layout", choices=["flat", "mirror"], default="flat")
    batch.add_argument("--limit", type=int, default=0)
    batch.add_argument("--dilate", type=int, default=4)
    batch.add_argument("--feather", type=float, default=1.5)
    batch.add_argument("--no-overwrite", action="store_true")
    batch.set_defaults(func=_batch)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        argv = ["serve"]
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
