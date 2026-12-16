from aws_cdk import SecretValue, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_sqs as sqs
from constructs import Construct

WEBHOOK_SECRET = "safeship/slack-webhook"


class NotificationsStack(Stack):
    """Release events from the pipeline to a Slack channel, through EventBridge.

    The Slack incoming webhook URL is a credential: it lives in Secrets Manager
    (WEBHOOK_SECRET, created by hand) and reaches the template only as a dynamic reference.
    Posts: a release waiting for approval, any failed action (a CodeDeploy rollback fails
    its deploy action), and every release's end state.
    """

    def __init__(self, scope: Construct, construct_id: str, *, pipeline_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        connection = events.Connection(
            self, "SlackConnection",
            # Slack authenticates incoming webhooks by URL; EventBridge requires some
            # authorization on a connection, so this header carries nothing secret.
            authorization=events.Authorization.api_key("X-Safeship", SecretValue.unsafe_plain_text("release-events")),
        )
        slack = events.ApiDestination(
            self, "Slack", connection=connection, rate_limit_per_second=1,
            endpoint=SecretValue.secrets_manager(WEBHOOK_SECRET).unsafe_unwrap(),  # a {{resolve:...}} reference
        )
        dead_letters = sqs.Queue(self, "SlackDeadLetters", enforce_ssl=True)

        def post(rule_id: str, detail_type: str, detail: dict, text: str) -> None:
            rule = events.Rule(self, rule_id, event_pattern=events.EventPattern(
                source=["aws.codepipeline"], detail_type=[detail_type],
                detail={"pipeline": [pipeline_name], **detail},
            ))
            rule.add_target(targets.ApiDestination(
                slack, dead_letter_queue=dead_letters,
                event=events.RuleTargetInput.from_object({"text": text}),
            ))

        execution = events.EventField.from_path("$.detail.execution-id")
        stage = events.EventField.from_path("$.detail.stage")
        action = events.EventField.from_path("$.detail.action")
        post("ApprovalNeeded", "CodePipeline Action Execution State Change",
             {"state": ["STARTED"], "type": {"category": ["Approval"]}},
             f":raised_hand: safeship release {execution} is waiting for approval to go to {stage}.")
        post("ActionFailed", "CodePipeline Action Execution State Change",
             {"state": ["FAILED"]},
             f":x: safeship release {execution}: {stage} / {action} failed "
             "(a deploy action fails when CodeDeploy rolls back).")
        post("ReleaseEnded", "CodePipeline Pipeline Execution State Change",
             {"state": ["SUCCEEDED", "FAILED", "STOPPED"]},
             f"safeship release {execution} ended: {events.EventField.from_path('$.detail.state')}.")
