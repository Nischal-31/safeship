import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.build import BuildStack
from stacks.common import CodeArtifactRepo

ARN = "arn:aws:codeconnections:us-east-1:111111111111:connection/abc"
REPO = CodeArtifactRepo("d", "arn:aws:codeartifact:us-east-1:111111111111:domain/d", "r", "arn:r")


def template() -> Template:
    stack = BuildStack(
        cdk.App(), "Test", env=cdk.Environment(account="111111111111", region="us-east-1"),
        connection_arn=ARN, github_owner="o", github_repo="r", codeartifact=REPO,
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


def test_build_runs_only_on_push_to_master():
    template().has_resource_properties("AWS::CodeBuild::Project", {
        "Triggers": {"Webhook": True, "FilterGroups": [[
            {"Type": "EVENT", "Pattern": "PUSH"},
            {"Type": "HEAD_REF", "Pattern": "^refs/heads/master$"},
        ]]},
        "Environment": Match.object_like({"PrivilegedMode": True}),
    })
