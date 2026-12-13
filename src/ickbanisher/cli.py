"""Command line: ickbanisher bridge | distill | add | rm | list | rollback | url."""

import argparse
import sys

from . import bridge, config, distill, rules


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="ickbanisher", description=__doc__.split(":")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bridge", help="run the localhost bridge (systemd runs this)")
    d = sub.add_parser("distill", help="learn rules from new events (the timer runs this)")
    d.add_argument("--dry-run", action="store_true", help="print the change, write nothing")
    for name, verb in (("add", "add a pinned rule"), ("rm", "remove a rule")):
        sub.add_parser(name, help=verb).add_argument(
            "rule", help="r/sub, u/user, d:domain, k:phrase, k:/regex/i, r/sub:phrase"
        )
    sub.add_parser("list", help="show all rules")
    sub.add_parser("rollback", help="restore learned rules from before the last distill")
    sub.add_parser("url", help="print the userscript install link")
    args = p.parse_args(argv)

    try:
        cfg = config.load()
        state = cfg["state_dir"]
        if args.cmd == "bridge":
            bridge.serve(cfg)
        elif args.cmd == "distill":
            print(distill.run(cfg, dry_run=args.dry_run), end="")
        elif args.cmd == "add":
            rules.update(state, lambda r: rules.add(r, args.rule))
        elif args.cmd == "rm":
            rules.update(state, lambda r: rules.remove(r, args.rule))
        elif args.cmd == "list":
            current = rules.load(state)
            print(f"version {current['version']}")
            for source in ("pinned", "learned"):
                for kind, items in current[source].items():
                    for item in items:
                        why = (
                            f"  # {item['reason']}"
                            if isinstance(item, dict) and item.get("reason")
                            else ""
                        )
                        print(f"{source:8} {rules.terse(kind, item)}{why}")
        elif args.cmd == "rollback":
            rules.rollback(state)
        elif args.cmd == "url":
            print(f"http://127.0.0.1:{cfg['port']}/{config.token(cfg)}/ickbanisher.user.js")
    except FileNotFoundError as e:
        sys.exit(f"ickbanisher: {e.filename} not found")
    except (ValueError, TypeError, RuntimeError, OSError) as e:
        sys.exit(f"ickbanisher: {e}")


if __name__ == "__main__":
    main()
