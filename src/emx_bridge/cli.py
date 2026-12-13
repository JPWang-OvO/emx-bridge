"""JSON-only stdout contract; nonzero exit codes describe command failure."""

import argparse
import json
import sys
from pathlib import Path

from .client import EmxClient, LaunchUncertainError, WaitTimeoutError
from .models import Configuration, json_text, request_adapter


def main(argv=None):
    parser = argparse.ArgumentParser(prog="eb")
    parser.add_argument("--config")
    parser.add_argument("--profile")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run").add_argument("request")
    sub.add_parser("models")
    characterize = sub.add_parser("characterize")
    characterize.add_argument("run_id")
    characterize.add_argument("settings")
    characterize.add_argument("--output", required=True)
    for command in ("status", "wait", "report", "cancel"):
        command_parser = sub.add_parser(command)
        command_parser.add_argument("run_id")
        if command in ("wait", "cancel"):
            command_parser.add_argument("--timeout", type=float, default=600 if command == "wait" else 30)
        if command == "report":
            command_parser.add_argument("--offset", type=int, default=0)
            command_parser.add_argument("--limit", type=int, default=100)
    sub.add_parser("schema").add_argument("--config-schema", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "schema":
            result = Configuration.model_json_schema() if args.config_schema else request_adapter.json_schema()
        else:
            with EmxClient.from_config(args.config, profile=args.profile) as client:
                if args.command == "run":
                    result = client.run(request_adapter.validate_json(Path(args.request).read_text(encoding="utf-8")))
                elif args.command == "models":
                    result = client.models()
                elif args.command == "characterize":
                    result = client.characterize(args.run_id, json.loads(Path(args.settings).read_text(encoding="utf-8")), output_dir=args.output)
                elif args.command in ("wait", "cancel"):
                    result = getattr(client, args.command)(args.run_id, timeout=args.timeout)
                elif args.command == "report":
                    result = client.report(args.run_id, offset=args.offset, limit=args.limit)
                else:
                    result = client.status(args.run_id)
        print(json_text(result), end="")
        return 0
    except WaitTimeoutError as exc:
        print(json_text({"error": str(exc), "run": exc.state}), end="")
        return 2
    except LaunchUncertainError as exc:
        print(json_text({"error": str(exc), "run_id": exc.run_id, "run_dir": exc.run_dir}), end="")
        return 3
    except Exception as exc:
        print(json_text({"error": type(exc).__name__, "message": str(exc)}), end="")
        return 1


if __name__ == "__main__":
    sys.exit(main())
