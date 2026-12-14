"""Owner-side one-use argv approval. Run on the owner's Mac, never in a worker."""
import argparse
import json
import secrets
import subprocess
import time
from pathlib import Path

KEY = Path.home() / ".config/hermes-worker/owner"
NAMESPACE = "hermes-worker-v1"


def issue(key, worker, argv, files, fields):
    claim = {"worker": worker, "argv": argv, "read_files": files, "fields": fields,
             "result": "json_fields" if fields else "exit_only", "expires": int(time.time()) + 600,
             "nonce": secrets.token_hex(16)}
    data = json.dumps(claim, separators=(",", ":"))
    sig = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE],
                         input=data, capture_output=True, text=True, check=True)
    return json.dumps({"data": data, "signature": sig.stdout})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True, choices=["coder", "expert"])
    parser.add_argument("--read", action="append", default=[], help="Specific login file relative to HOME")
    parser.add_argument("--field", action="append", default=[], help="Allow a specific top-level JSON scalar")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv or not argv[0].startswith("/usr/bin/"):
        parser.error("Use -- /usr/bin/program arg ...")
    print(json.dumps({"worker": args.worker, "argv": argv, "files": args.read, "output_fields": args.field}))
    print("Only approve reviewed commands. Never approve secret export, shell or plugin execution.")
    if input("Type APPROVE for one invocation within 10 minutes: ") != "APPROVE":
        raise SystemExit("Cancelled")
    packet = issue(KEY, args.worker, argv, args.read, args.field)
    destination = ".hermes/credentials/worker-approvals/" + args.worker
    remote = ("umask 077; cd " + destination + " && tmp=$(mktemp .incoming.XXXXXXXX) && "
              'cat > "$tmp" && mv "$tmp" "$tmp.grant"')
    subprocess.run(["ssh", "-o", "BatchMode=yes", "hermes3", remote], input=packet, text=True, check=True)
    print("Approved once. Ask the same worker to execute the exact argv.")


if __name__ == "__main__":
    main()
