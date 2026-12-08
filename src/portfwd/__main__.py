"""`portfwd` opens the TUI; subcommands do the same things from scripts."""

from __future__ import annotations

import argparse
import sys

from .core import Forward, ForwardError, Manager, parse_ports


def _select(m: Manager, keys: list[str]) -> list[Forward]:
    if not keys:
        return list(m.forwards)
    found: list[Forward] = []
    for key in keys:
        matches = m.find(key)
        if not matches:
            raise ForwardError(f"nothing matches {key!r} (try an id, name, host or port)")
        found += [f for f in matches if f not in found]
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="portfwd", description="Manage SSH port forwards. Run with no command for the TUI.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("ls", help="list forwards and their status")
    add = sub.add_parser("add", help="add forwards, e.g. `portfwd add compute1 8888,8889 --up`")
    add.add_argument("host")
    add.add_argument("ports", help="8888 / 8888,8889 / 8080:80 (local:remote)")
    add.add_argument("--target", default="localhost", help="host the far side connects to (default localhost)")
    add.add_argument("-R", "--reverse", action="store_true", help="open the port on the remote instead")
    add.add_argument("--name", default="")
    add.add_argument("--up", action="store_true", help="start them right away")
    for name, text in [("up", "start"), ("down", "stop"), ("rm", "delete")]:
        p = sub.add_parser(name, help=f"{text} forwards (all of them if none named)" if name != "rm" else "delete forwards")
        p.add_argument("which", nargs="*" if name != "rm" else "+", help="ids, names, hosts or ports")
    args = ap.parse_args(argv)

    if args.cmd is None:
        from .app import run

        run()
        return 0

    m = Manager()
    try:
        if args.cmd == "ls":
            if not m.forwards:
                print("no forwards; add one with `portfwd add HOST PORTS` or in the TUI")
            for f in m.forwards:
                st = m.status(f.id)
                note = f"  {st.detail}" if st.detail else ""
                print(f"{f.id}  {st.state:<8}  {f.listen:<22} -> {f.target}{note}")
        elif args.cmd == "add":
            for lp, rp in parse_ports(args.ports):
                f = m.add(Forward(args.host, lp, rp, args.target, args.reverse, args.name))
                if args.up:
                    m.start(f.id)
                print(f"added {f.id}  {f.listen} -> {f.target}")
        elif args.cmd == "up":
            errors = 0
            for f in _select(m, args.which):
                try:
                    m.start(f.id)
                    print(f"started {f.label}")
                except ForwardError as e:
                    errors += 1
                    print(f"{f.label}: {e}", file=sys.stderr)
            return 1 if errors else 0
        elif args.cmd == "down":
            for f in _select(m, args.which):
                m.stop(f.id)
                print(f"stopped {f.label}")
        elif args.cmd == "rm":
            for f in _select(m, args.which):
                m.remove(f.id)
                print(f"deleted {f.label}")
    except ForwardError as e:
        print(f"portfwd: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
