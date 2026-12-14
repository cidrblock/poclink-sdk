"""poclink CLI: poclink login|devices|history GID|listen GID|send UID GID TEXT|download GID [N] [DIR]|bot GID [--offer] [--seconds N]"""
import json
import os
import sys

from .client import Client


def _p(x):
    print(json.dumps(x, indent=2, ensure_ascii=False))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.exit(__doc__)
    c = Client.from_env()
    info = c.login()
    cmd = argv.pop(0)
    if cmd == "login":
        _p({"account": c.account, "hosts": c.hosts, "regionId": c.region_id, "cached": info.get("cached", False)})
    elif cmd == "devices":
        _p(c.terminal.query_bind())
    elif cmd == "history":
        _p(c.records.history(int(argv[0]), size=int(argv[1]) if len(argv) > 1 else 20))
    elif cmd == "listen":
        for r in c.records.poll_new(int(argv[0])):
            _p(r)
            sys.stdout.flush()
    elif cmd == "send":
        _p(c.messages.send_text(int(argv[0]), int(argv[1]), argv[2]))
    elif cmd == "bot":
        from .bots import BotLink
        link = BotLink(c, int(argv[0]), c.me()["User_ID"])
        if "--offer" in argv:
            link.offer()
        link.on("*", lambda env, l: _p(env))
        secs = float(argv[argv.index("--seconds") + 1]) if "--seconds" in argv else None
        link.run(duration=secs)
    elif cmd == "download":
        gid, n = int(argv[0]), int(argv[1]) if len(argv) > 1 else 1
        d = argv[2] if len(argv) > 2 else "."
        for r in c.records.iter_history(gid, limit=50):
            if r.get("path"):
                print(c.records.download(r, os.path.join(d, os.path.basename(r["path"]))))
                n -= 1
                if n <= 0:
                    break
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
