import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.build import BuildStack
from stacks.log_retention import LambdaLogRetention



def template() -> Template:
    stack = BuildStack(
        cdk.App(), "Test", env=cdk.Environment(account="111111111111", region="us-east-1"),
        deploy_accounts=["222222222222", "333333333333"],
    )
    return Template.from_stack(stack)


def test_repositories_are_immutable_and_kms_encrypted():
    t = template()
    t.resource_count_is("AWS::ECR::Repository", 3)
    t.all_resources_properties("AWS::ECR::Repository", {
        "ImageTagMutability": "IMMUTABLE",
        "EncryptionConfiguration": {"EncryptionType": "KMS", "KmsKey": Match.any_value()},
    })


def test_enhanced_scanning_covers_safeship_repositories():
    template().has_resource_properties("AWS::ECR::RegistryScanningConfiguration", {
        "ScanType": "ENHANCED",
        "Rules": [{"ScanFrequency": "CONTINUOUS_SCAN",
                   "RepositoryFilters": [{"Filter": "safeship/*", "FilterType": "WILDCARD"}]}],
    })


def test_cosign_key_is_asymmetric_and_retained():
    template().has_resource("AWS::KMS::Key", {
        "Properties": Match.object_like({"KeySpec": "ECC_NIST_P256", "KeyUsage": "SIGN_VERIFY"}),
        "DeletionPolicy": "Retain",
    })


def test_only_deploy_accounts_may_pull():
    template().has_resource_properties("AWS::ECR::Repository", {
        "RepositoryPolicyText": {"Statement": [Match.object_like({
            "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
            "Effect": "Allow",
            "Principal": {"AWS": [
                {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, ":iam::222222222222:root"]]},
                {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, ":iam::333333333333:root"]]},
            ]},
        })]},
    })


def test_lambda_in_deploy_accounts_can_pull_the_notifier_image():
    repos = template().find_resources("AWS::ECR::Repository")
    notifier = next(r for r in repos.values() if r["Properties"]["RepositoryName"] == "safeship/notifier")
    statements = notifier["Properties"]["RepositoryPolicyText"]["Statement"]
    lam = next(s for s in statements if s["Principal"] == {"Service": "lambda.amazonaws.com"})
    assert "arn:aws:lambda:us-east-1:222222222222:function:safeship-*" in str(lam["Condition"])


def test_every_lambda_logs_to_a_log_group_that_expires_and_is_deleted_with_the_stack():
    stack = BuildStack(
        cdk.App(), "Test", env=cdk.Environment(account="111111111111", region="us-east-1"),
        deploy_accounts=["222222222222", "333333333333"],
    )
    cdk.Aspects.of(stack).add(LambdaLogRetention())
    t = Template.from_stack(stack)
    functions = t.find_resources("AWS::Lambda::Function")
    assert functions
    groups = t.find_resources("AWS::Logs::LogGroup")
    for name, fn in functions.items():
        ref = fn["Properties"]["LoggingConfig"]["LogGroup"]["Ref"]
        assert groups[ref]["Properties"]["RetentionInDays"] == 14, name
        assert groups[ref]["DeletionPolicy"] == "Delete", name
