"""Wait until an Antigravity agent finishes, then print its last reply.

    python examples/notify_when_idle.py latest
    python examples/notify_when_idle.py passkeys && say "agent is done"

Read-only: nothing is sent to the agent.
"""
import sys
import time

from agy_connect import Agy, AgyError


def main() -> int:
    ident = sys.argv[1] if len(sys.argv) > 1 else "latest"
    try:
        agy = Agy()
        conv = agy.resolve(ident)
        print(f"watching {conv['title'] or conv['id'][:8]} ({conv['status'].lower()})", file=sys.stderr)
        while agy.summary(conv["id"])["status"] != "IDLE":
            time.sleep(2)
        replies = agy.read(conv["id"], last=1, only=["agent"], full=True)["steps"]
    except AgyError as e:
        print(f"agy-connect: {e}", file=sys.stderr)
        return 2
    print(replies[0]["text"] if replies else "(no text reply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
