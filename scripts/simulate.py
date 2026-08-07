"""
CLI wrapper for /simulate
"""

import argparse
import json
import os
import subprocess
import sys

GH_REPO = os.getenv("GH_REPO")


def load_payload_file(file_path):
    """Load a recorded webhook payload from file"""
    with open(file_path) as f:
        return json.load(f)


def synthesize_payload(issue_number, event_type):
    """Synthesize a webhook payload from live issue data"""
    # Get issue data using gh CLI
    result = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", GH_REPO, "--json", "title,body,labels,state,number"],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        print(f"Failed to fetch issue: {result.stderr}")
        return None

    issue_data = json.loads(result.stdout)

    # Construct minimal webhook payload
    payload = {
        "action": event_type,
        "issue": {
            "number": issue_data["number"],
            "title": issue_data["title"],
            "body": issue_data["body"],
            "state": issue_data["state"],
            "labels": [{"name": l["name"]} for l in issue_data.get("labels", [])]
        },
        "repository": {
            "full_name": GH_REPO
        },
        "sender": {
            "login": "simulation"
        }
    }

    return payload


def send_to_controller(payload):
    """Send payload to the controller's /simulate endpoint"""
    import httpx

    response = httpx.post(
        "http://localhost:8000/simulate",
        json=payload,
        headers={"Content-Type": "application/json"}
    )

    if response.status_code == 202:
        print("Payload accepted for processing")
        return True
    else:
        print(f"Failed to send payload: {response.status_code}")
        print(response.text)
        return False


def main():
    parser = argparse.ArgumentParser(description="Simulate webhook events")
    group = parser.add_mutually_exclusive_group(required=True)

    group.add_argument("--file", help="Path to recorded payload file")
    group.add_argument("--issue", type=int, help="Issue number to synthesize payload from")

    parser.add_argument("--event", default="opened", help="Event type (for --issue mode)")

    args = parser.parse_args()

    if args.file:
        payload = load_payload_file(args.file)
    else:
        payload = synthesize_payload(args.issue, args.event)

    if not payload:
        sys.exit(1)

    print(f"Sending simulated payload...")
    print(json.dumps(payload, indent=2))

    if send_to_controller(payload):
        sys.exit(0)
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
