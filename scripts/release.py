"""Start a release of the safeship pipeline and follow it.

Usage: release.py [--revision <commit>]   (default: the head of master)

Exits 0 when the release succeeds or stops at the production approval, non-zero if it
fails. Progress goes to stderr; the released commit is the last line on stdout.
"""
import argparse
import sys
import time

import boto3

PIPELINE = "safeship"


def awaiting_approval(state: dict, execution_id: str) -> bool:
    for stage in state["stageStates"]:
        if stage.get("latestExecution", {}).get("pipelineExecutionId") != execution_id:
            continue
        for action in stage.get("actionStates", []):
            if action["actionName"] == "Approve" and action.get("latestExecution", {}).get("status") == "InProgress":
                return True
    return False


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--revision", help="commit to release instead of the head of master")
    p.add_argument("--profile", default="safeship-tooling")
    a = p.parse_args()
    cp = boto3.Session(profile_name=a.profile).client("codepipeline")
    kwargs = {"name": PIPELINE}
    if a.revision:
        kwargs["sourceRevisions"] = [
            {"actionName": "GitHub", "revisionType": "COMMIT_ID", "revisionValue": a.revision},
        ]
    execution_id = cp.start_pipeline_execution(**kwargs)["pipelineExecutionId"]
    print(f"release {execution_id} started", file=sys.stderr)
    while True:
        time.sleep(20)
        execution = cp.get_pipeline_execution(pipelineName=PIPELINE, pipelineExecutionId=execution_id)["pipelineExecution"]
        revision = execution["artifactRevisions"][0]["revisionId"] if execution.get("artifactRevisions") else "?"
        if execution["status"] != "InProgress":
            break
        if awaiting_approval(cp.get_pipeline_state(name=PIPELINE), execution_id):
            print(f"release {execution_id} is waiting for approval in the CodePipeline console", file=sys.stderr)
            print(revision)
            return
    print(f"release {execution_id}: {execution['status']}", file=sys.stderr)
    print(revision)
    sys.exit(0 if execution["status"] == "Succeeded" else 1)


if __name__ == "__main__":
    main()
