import release


def state(execution_id, approve_status):
    return {"stageStates": [
        {"stageName": "Staging", "latestExecution": {"pipelineExecutionId": execution_id}, "actionStates": []},
        {"stageName": "Production", "latestExecution": {"pipelineExecutionId": execution_id},
         "actionStates": [{"actionName": "Approve", "latestExecution": {"status": approve_status}}]},
    ]}


def test_waiting_for_approval_only_counts_this_release():
    assert release.awaiting_approval(state("e1", "InProgress"), "e1")
    assert not release.awaiting_approval(state("e1", "Succeeded"), "e1")
    assert not release.awaiting_approval(state("e0", "InProgress"), "e1")
