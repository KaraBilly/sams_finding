from .cli import build_parser
from .commands import run_analyze, run_note, run_notify_feishu

_HANDLERS = {
    "analyze": run_analyze,
    "note": run_note,
    "notify-feishu": run_notify_feishu,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return _HANDLERS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
