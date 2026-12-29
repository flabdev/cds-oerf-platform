"""Compute, API Gateway, and Lambda stack for the OERF platform.

Provisions the channel router, evidence analyzer, report generator, WebSocket
API, stream broadcaster, inbound queue, and ingest rule.
One role, one 30-day log group, and active tracing per function.
"""

from __future__ import annotations

import json
import os
import re

from aws_cdk import (
    CfnOutput,
    CustomResource,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigatewayv2 as apigwv2,
    aws_apigatewayv2_authorizers as authorizers,
    aws_apigatewayv2_integrations as integrations,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_lambda_event_sources as event_sources,
    aws_logs as logs,
    aws_sns as sns,
    aws_sns_subscriptions as subscriptions,
    aws_sqs as sqs,
    custom_resources as cr,
)
from constructs import Construct

from infra.constructs.agentcore_runtime import AgentCoreRuntime
from infra.constructs.bedrock_guardrail import BedrockGuardrail
from infra.constructs.social_messaging_arns import phone_number_arn
from infra.constructs.waba_event_destination import WabaEventDestination
from infra.iam_conditions import pin_source_account
from infra.naming import Stage, qualify_dev_names
from infra.runtime_asset import LAMBDA_RUNTIME, runtime_code_args
from infra.stacks.data_stack import OerfDataStack
from infra.step_functions import (
    COLD_CHAIN_DOMAIN,
    handler_construct_id,
    registered_domains,
    step_function_names,
    workflow_for,
)
from oerf.platform.ingest.signals import SIGNAL_REGISTRY

# Task-token APIs have no resource type in the IAM Service Authorization
# Reference. The resource stays "*"; see docs/security/iam-exceptions.md.
_TASK_TOKEN_ACTIONS = ["states:SendTaskSuccess"]
_INBOUND_TIMEOUT = Duration.seconds(30)
_VISIBILITY_MULTIPLE = 6
_DEFAULT_INGEST_CONCURRENCY = 5
_DEFAULT_MODEL_ID = "amazon.nova-lite-v1:0"

#: Step phases that only ever put a new item; they never update the META row.
#: ``generate_report`` reads and writes the report bucket, ``no_response``
#: records the timeout on the same row it created, and ``open`` pins the
#: snapshot the ingest rule already wrote. Verify transitions the incident META
#: row, so it needs UpdateItem as well as its reading/timeline Query permission.
_NO_UPDATE_PHASES = frozenset(
    {"qa", "diagnose", "open", "generate_report", "no_response"}
)


def _with_dev_name(
    stage: Stage,
    environment: dict[str, str],
    key: str,
    value: str,
) -> dict[str, str]:
    """Add a name env var on dev only.

    The handler defaults to the main value. Setting the same key on main
    would add a line the current template does not have.
    """

    if stage.is_main:
        return environment
    return {**environment, key: value}


def _state_machine_arns_json(data_stack: OerfDataStack) -> str:
    """The ingest domain -> state machine ARN map, encoded as JSON."""

    return json.dumps(
        {
            domain: machine.state_machine_arn
            for domain, machine in data_stack.state_machines.items()
        },
        separators=(",", ":"),
    )


def _context_enabled(scope: Construct, key: str, *, default: bool) -> bool:
    """Read a boolean CDK context value. Missing context returns ``default``."""
    raw = scope.node.try_get_context(key)
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"false", "0", "no"}


# Standard SNS topic ARN in this partition. A FIFO name is still one topic name.
_SNS_TOPIC_ARN = re.compile(
    r"^arn:aws:sns:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):(?P<name>[A-Za-z0-9_.-]{1,256})$"
)


def _shared_inbound_topic_arn(scope: Construct, stage: Stage) -> str | None:
    """Main's inbound topic, imported by dev. Unset keeps this stage's own topic.

    The WABA event destination stays on main. Dev subscribes its queue to that
    topic instead of calling ``PutWhatsAppBusinessAccountEventDestinations``.
    """

    raw = _context_str(scope, "whatsapp:sharedInboundTopicArn").strip()
    if not raw:
        return None
    if stage.is_main:
        raise ValueError(
            "whatsapp:sharedInboundTopicArn cannot be set for stage=main. "
            "Main owns the WhatsApp event destination. "
            "Pass the ARN only with stage=dev."
        )
    stack = Stack.of(scope)
    match = _SNS_TOPIC_ARN.fullmatch(raw)
    if (
        match is None
        or match.group("region") != stack.region
        or match.group("account") != stack.account
    ):
        raise ValueError(
            "whatsapp:sharedInboundTopicArn must be an SNS topic ARN "
            "in this stack's account and region."
        )
    return raw


def _context_str(scope: Construct, key: str, default: str = "") -> str:
    """Read a string CDK context value. Missing context returns ``default``."""
    raw = scope.node.try_get_context(key)
    if raw is None:
        return default
    return str(raw)


def _context_int(scope: Construct, key: str, default: int) -> int:
    """Read an integer CDK context value. Missing context returns ``default``."""
    raw = scope.node.try_get_context(key)
    if raw is None or raw == "":
        return default
    return int(raw)


_TRACE_DELIVERY_IDS = ("TracesDeliverySource", "TracesDeliveryDest", "TracesDelivery")


def _trace_delivery_waits_for(runtime: Construct, data_stack: OerfDataStack) -> None:
    """X-Ray delivery fails until Transaction Search has made CloudWatch Logs the destination."""
    config = data_stack.transaction_search_config
    if config is None:
        raise RuntimeError(
            "agentcore:enabled is true but OerfDataStack has no TransactionSearchConfig"
        )
    for child_id in _TRACE_DELIVERY_IDS:
        child = runtime.node.try_find_child(child_id)
        if child is None:
            raise RuntimeError(f"AgentCore runtime is missing {child_id}")
        child.node.add_dependency(config)


class OerfComputeStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        data_stack: OerfDataStack,
        *,
        stage: Stage,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.stage = stage
        # The WABA has one event destination. Main owns it. Dev must not
        # pass the id, or synthesis would try to replace main's destination.
        waba_id = _context_str(self, "whatsapp:wabaId")
        if waba_id and not stage.is_main:
            raise ValueError(
                "whatsapp:wabaId cannot be set for stage=dev. The WhatsApp "
                "Business Account has one event destination, and stage=main owns it. "
                "Synthesize dev without whatsapp:wabaId. Sending still uses "
                "whatsapp:phoneNumberId."
            )
        # Fail before the rest of the stack. An empty value leaves every
        # template identical to a synth that never heard of the key.
        shared_inbound_topic_arn = _shared_inbound_topic_arn(self, stage)
        phone_param = stage.ssm("whatsapp/phone-number-id")
        demo_numbers_param = stage.ssm("demo-numbers/*")
        dashboard_client_param = stage.ssm("ws-allowed-clients/dashboard")

        # Shared asset. Packaged from the repo root so imports stay ``oerf.*``
        # and do not shadow the stdlib ``platform`` module. The allow-list is
        # ``oerf``, ``domains``, and ``sim``, which keeps the demo shipment
        # seed data available to ``seed_demo_devices``. The same zip vendors
        # pydantic and jsonschema for manylinux2014 and ``LAMBDA_RUNTIME``.
        lambda_code = lambda_.Code.from_asset(".", **runtime_code_args())

        # Demo rows for t1, t2, and sbx. A normal deploy leaves the registry
        # alone. Context demo:seedDevices=true writes them; PutItem is safe to
        # run again. Delete of the resource does not remove the rows.
        if _context_enabled(self, "demo:seedDevices", default=False):
            self.device_seed_fn = self._function(
                "DeviceSeedFunction",
                function_name=stage.res("device-seed"),
                handler="oerf.platform.channels.devices.seed_handler",
                code=lambda_code,
                timeout=Duration.seconds(30),
                environment=_with_dev_name(
                    stage,
                    {"ROUTING_TABLE_NAME": data_stack.routing_table.table_name},
                    "SEED_PHYSICAL_ID",
                    stage.res("demo-device-seed"),
                ),
            )
            data_stack.routing_table.grant_write_data(self.device_seed_fn)
            seed_provider = cr.Provider(
                self,
                "DeviceSeedProvider",
                on_event_handler=self.device_seed_fn,
            )
            CustomResource(
                self,
                "DemoDeviceSeed",
                service_token=seed_provider.service_token,
                properties={"SeedVersion": "1"},
            )

        # ---------------------------------------------------------
        # 1. Channel Router Lambda (ADR-008)
        # ---------------------------------------------------------
        ses_source_email = os.environ.get("SES_SOURCE_EMAIL", "")
        # Live channel sends only when context channels:live is true.
        channels_live = _context_enabled(self, "channels:live", default=False)
        channel_mock = "false" if channels_live else "true"
        whatsapp_phone_number_id = _context_str(self, "whatsapp:phoneNumberId").strip()
        if channels_live and not whatsapp_phone_number_id:
            raise ValueError(
                "channels:live requires whatsapp:phoneNumberId so "
                "social-messaging:SendWhatsAppMessage and "
                "GetWhatsAppMessageMedia are scoped to that phone-number-id ARN"
            )
        router_environment = {
            "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
            "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
            "TENANT_TABLE_NAME": data_stack.tenant_table.table_name,
            "USE_MOCK_WHATSAPP": channel_mock,
            "USE_MOCK_SMS": channel_mock,
            "WHATSAPP_PHONE_NUMBER_ID": whatsapp_phone_number_id,
            "WA_PHONE_NUMBER_ID_PARAM": phone_param,
            "SES_SOURCE_EMAIL": ses_source_email,
            "USE_MOCK_EMAIL": channel_mock,
        }
        # Absent means today's template names. Set only for dev, and only
        # after the dev URL-button copies are approved (context flag).
        if not stage.is_main and _context_enabled(
            self, "whatsapp:stageUrlTemplates", default=False
        ):
            router_environment["WHATSAPP_STAGE_URL_TEMPLATES"] = "true"
        self.channel_router_fn = self._function(
            "ChannelRouterFunction",
            function_name=stage.res("channel-router"),
            handler="oerf.platform.channels.router.handler",
            code=lambda_code,
            timeout=Duration.seconds(30),
            environment=_with_dev_name(
                stage,
                router_environment,
                "DEMO_NUMBERS_PREFIX",
                stage.ssm("demo-numbers"),
            ),
        )
        data_stack.routing_table.grant_read_write_data(self.channel_router_fn)
        incident_arn = data_stack.incident_table.table_arn
        tenant_arn = data_stack.tenant_table.table_arn
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["dynamodb:Query"], resources=[tenant_arn])
        )
        # ENG# lives on the incident table. CONTACTENG# is written in the same
        # transaction as the engagement row. The transaction is authorised by
        # the item-level actions.
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                ],
                resources=[incident_arn],
            )
        )
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem"],
                resources=[tenant_arn],
            )
        )
        if ses_source_email:
            # SESv2 SendEmail authorizes as ses:SendEmail on the identity ARN.
            self.channel_router_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["ses:SendEmail"],
                    resources=[
                        f"arn:aws:ses:{self.region}:{self.account}:identity/{ses_source_email}"
                    ],
                )
            )
        # sns:Publish to a phone number has no resource ARN. SMS stays on SNS
        # (OERF-116): Pinpoint origination is not in this account, and the
        # engagement path is mocked until channels:live. See ADR-008.
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sns:Publish"],
                resources=["*"],
            )
        )
        # social-messaging:SendWhatsAppMessage requires resource type phone-number-id.
        # The ARN id drops a leading phone-number-id- prefix.
        if whatsapp_phone_number_id:
            whatsapp_resources = [
                phone_number_arn(self.region, self.account, whatsapp_phone_number_id)
            ]
        else:
            # Mocked synth has no phone-number-id ARN. Live synth is rejected
            # above. See docs/security/iam-exceptions.md.
            whatsapp_resources = ["*"]
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["social-messaging:SendWhatsAppMessage"],
                resources=whatsapp_resources,
            )
        )
        # WA_PHONE_NUMBER_ID_PARAM names the SSM parameter. The router reads
        # it once per process and uses WHATSAPP_PHONE_NUMBER_ID only when
        # this name is unset. GetParameter is limited to that one parameter.
        # The ARN drops the leading slash.
        self.channel_router_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    (
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                        f"{phone_param}"
                    ),
                    (
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                        f"{demo_numbers_param}"
                    ),
                ],
            )
        )

        # ---------------------------------------------------------
        # 2. Bedrock Vision Evidence Extractor Lambda (ADR-006)
        # ---------------------------------------------------------
        # Live Bedrock calls use the same channels:live flag as the channel mocks.
        # ADR-020: amazon.nova-lite-v1:0, in-region on demand in us-east-1.
        # The model card publishes a bedrock-runtime endpoint for this id and
        # the sample Invoke uses the bare id, so the resource is the
        # foundation-model ARN. Converse is authorized as bedrock:InvokeModel.
        # ApplyGuardrail covers the guardrail and the US profile in each
        # destination region. See BedrockGuardrail.apply_resources.
        self.guardrail = BedrockGuardrail(self, "Guardrail", stage=stage)
        bedrock_model_id = _context_str(self, "bedrock:modelId", _DEFAULT_MODEL_ID)
        bedrock_mock = "false" if _context_enabled(self, "channels:live", default=False) else "true"
        self.evidence_analyzer_fn = self._function(
            "EvidenceAnalyzerFunction",
            function_name=stage.res("evidence-analyzer"),
            handler="oerf.platform.evidence.vision.handler",
            code=lambda_code,
            timeout=Duration.seconds(60),
            environment={
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "TENANT_TABLE_NAME": data_stack.tenant_table.table_name,
                "EVIDENCE_BUCKET_NAME": data_stack.evidence_bucket.bucket_name,
                "BEDROCK_MODEL_ID": bedrock_model_id,
                "USE_MOCK_BEDROCK": bedrock_mock,
                "GUARDRAIL_ID": self.guardrail.guardrail_id,
                "GUARDRAIL_VERSION": self.guardrail.guardrail_version,
            },
        )
        # EventBridge avoids an S3 bucket -> compute Lambda cross-stack reference.
        # One wildcard keeps the rule under EventBridge complexity limits; the
        # analyzer accepts only incident-scoped inbound jpg, png, and webp keys.
        data_stack.evidence_bucket.grant_read(self.evidence_analyzer_fn)
        evidence_rule = events.Rule(
            self,
            "EvidenceObjectCreatedRule",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["Object Created"],
                detail={
                    "bucket": {"name": [data_stack.evidence_bucket.bucket_name]},
                    "object": {"key": [{"wildcard": "tenants/*/inbound/*"}]},
                },
            ),
        )
        evidence_rule.add_target(targets.LambdaFunction(self.evidence_analyzer_fn))
        data_stack.incident_table.grant_read_write_data(self.evidence_analyzer_fn)
        self.evidence_analyzer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[f"arn:aws:bedrock:{self.region}::foundation-model/{bedrock_model_id}"],
            )
        )
        self.evidence_analyzer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:ApplyGuardrail"],
                resources=self.guardrail.apply_resources,
            )
        )

        # ---------------------------------------------------------
        # 3. Report Generator Lambda (ADR-006)
        # ---------------------------------------------------------
        # generator.py reads the incident and writes the report bucket.
        # It does not call SES. ADR-008 keeps channel send on the router.
        self.report_generator_fn = self._function(
            "ReportGeneratorFunction",
            function_name=stage.res("report-generator"),
            handler="oerf.platform.report.generator.handler",
            code=lambda_code,
            timeout=Duration.seconds(30),
            environment={
                "REPORT_BUCKET_NAME": data_stack.report_bucket.bucket_name,
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "REPORT_PDF_BACKEND": "none",
            },
        )
        data_stack.report_bucket.grant_read_write(self.report_generator_fn)
        data_stack.incident_table.grant_read_data(self.report_generator_fn)

        # Cognito app client for the WebSocket $connect authorizer. The
        # construct id stays OerfHttpApiClient so the deployed client is kept.
        user_pool_client = data_stack.user_pool.add_client(
            "OerfHttpApiClient",
            user_pool_client_name=stage.res("http-api-client"),
            generate_secret=False,
        )

        # ---------------------------------------------------------
        # 4. WebSocket Handler & API Gateway (ADR-010)
        # ---------------------------------------------------------
        self.ws_handler_fn = self._function(
            "WsHandlerFunction",
            function_name=stage.res("ws-handler"),
            handler="oerf.platform.api.ws_handler.handler",
            code=lambda_code,
            timeout=Duration.seconds(10),
            environment={
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
            },
        )
        data_stack.routing_table.grant_read_write_data(self.ws_handler_fn)

        # $connect authorizer. cognito-idp:GetUser is authorized by the
        # caller's access token. Cognito does not evaluate IAM for that
        # operation, so this role has no cognito-idp statement.
        # https://docs.aws.amazon.com/cognito-user-identity-pools/latest/APIReference/API_GetUser.html
        self.ws_authorizer_fn = self._function(
            "WsAuthorizerFunction",
            function_name=stage.res("ws-authorizer"),
            handler="oerf.platform.api.ws_authorizer.handler",
            code=lambda_code,
            timeout=Duration.seconds(10),
            environment={
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
                "USER_POOL_ID": data_stack.user_pool.user_pool_id,
                "USER_POOL_CLIENT_ID": user_pool_client.user_pool_client_id,
                "ALLOWED_CLIENT_IDS": user_pool_client.user_pool_client_id,
                "DASHBOARD_CLIENT_PARAMETER": dashboard_client_param,
            },
        )
        # The dashboard client id is published by OerfApiStack. Naming the
        # parameter here does not reference that stack.
        self.ws_authorizer_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    (
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                        f"{dashboard_client_param}"
                    )
                ],
            )
        )
        data_stack.routing_table.grant_read_write_data(self.ws_authorizer_fn)
        ws_authorizer = authorizers.WebSocketLambdaAuthorizer(
            "OerfWsAuthorizer",
            self.ws_authorizer_fn,
            authorizer_name=stage.res("ws-authorizer"),
            identity_source=["route.request.querystring.token"],
        )

        self.ws_api = apigwv2.WebSocketApi(
            self,
            "OerfWebSocketApi",
            api_name=stage.res("ws-api"),
            connect_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "ConnectIntegration", self.ws_handler_fn
                ),
                authorizer=ws_authorizer,
            ),
            disconnect_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "DisconnectIntegration", self.ws_handler_fn
                )
            ),
            default_route_options=apigwv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "DefaultIntegration", self.ws_handler_fn
                )
            ),
        )

        # Selection stays $request.body.action. The subscribe body has no
        # action, so those frames hit $default. The handler stores either route.
        self.ws_api.add_route(
            "subscribe",
            integration=integrations.WebSocketLambdaIntegration(
                "SubscribeIntegration", self.ws_handler_fn
            ),
        )

        self.ws_stage = apigwv2.WebSocketStage(
            self,
            "WsProdStage",
            web_socket_api=self.ws_api,
            stage_name="prod",
            auto_deploy=True,
        )

        ws_callback_url = (
            f"https://{self.ws_api.api_id}.execute-api.{self.region}.amazonaws.com/"
            f"{self.ws_stage.stage_name}"
        )

        # ---------------------------------------------------------
        # 5. DynamoDB Stream Broadcaster Lambda (ADR-010)
        # ---------------------------------------------------------
        self.stream_broadcaster_fn = self._function(
            "StreamBroadcasterFunction",
            function_name=stage.res("stream-broadcaster"),
            handler="oerf.platform.api.stream_broadcaster.handler",
            code=lambda_code,
            timeout=Duration.seconds(15),
            environment={
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
                "WEBSOCKET_ENDPOINT": ws_callback_url,
            },
        )
        data_stack.routing_table.grant_read_write_data(self.stream_broadcaster_fn)
        # PostToConnection is execute-api:ManageConnections on POST /@connections.
        self.stream_broadcaster_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:ManageConnections"],
                resources=[
                    (
                        f"arn:aws:execute-api:{self.region}:{self.account}:"
                        f"{self.ws_api.api_id}/{self.ws_stage.stage_name}/POST/@connections/*"
                    )
                ],
            )
        )

        # DynamoEventSource adds dynamodb:ListStreams on Resource *.
        # ListStreams has no resource type. The stream read actions stay on
        # this table's stream ARN. See docs/security/iam-exceptions.md.
        # A failed batch is bisected, then sent here after 24 hours or the
        # retry limit. DynamoDB streams are not readable past 24 hours.
        self.stream_dlq = sqs.Queue(
            self,
            "StreamBroadcasterDlq",
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            retention_period=Duration.days(14),
        )
        # Incident META is pk TENANT#{tid}#INC#{id}, sk META. Timeline is
        # EVT#, the lock is OPEN_INCIDENT, and debounce/ingest use other
        # pk prefixes. The handler still requires the #INC# key.
        self.stream_broadcaster_fn.add_event_source(
            event_sources.DynamoEventSource(
                data_stack.incident_table,
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=10,
                retry_attempts=3,
                bisect_batch_on_error=True,
                max_record_age=Duration.hours(24),
                report_batch_item_failures=True,
                on_failure=event_sources.SqsDlq(self.stream_dlq),
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {
                                    "pk": {"S": lambda_.FilterRule.begins_with("TENANT#")},
                                    "sk": {"S": lambda_.FilterRule.is_equal("META")},
                                }
                            }
                        }
                    )
                ],
            )
        )

        # ---------------------------------------------------------
        # 6. Inbound topic, queue, and handler
        # ---------------------------------------------------------
        # EUM Social event destinations publish to a standard topic. FIFO is
        # not supported. No master_key: the topic is not encrypted with a
        # customer-managed KMS key, so there is no key policy to edit.
        self.inbound_topic = sns.Topic(
            self,
            "InboundTopic",
            display_name=stage.res("inbound"),
            fifo=False,
            enforce_ssl=True,
        )
        self.inbound_dlq = sqs.Queue(
            self,
            "InboundDlq",
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            retention_period=Duration.days(14),
        )
        self.inbound_queue = sqs.Queue(
            self,
            "InboundQueue",
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            visibility_timeout=Duration.seconds(
                _INBOUND_TIMEOUT.to_seconds() * _VISIBILITY_MULTIPLE
            ),
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=self.inbound_dlq,
            ),
        )
        # SqsSubscription() with no extra properties is main's subscription:
        # raw delivery off, no filter policy, no subscription redrive. The
        # queue redrive (maxReceiveCount 3) is a property of the queue.
        # When the shared ARN is set, the queue subscribes only to that topic.
        # The dev topic stays, with nothing publishing to it and no queue
        # grant, so a later publish there cannot deliver a second copy. The
        # queue logical id and the Lambda event source stay on InboundQueue.
        if shared_inbound_topic_arn is None:
            self.inbound_topic.add_subscription(subscriptions.SqsSubscription(self.inbound_queue))
        else:
            sns.Topic.from_topic_arn(
                self, "SharedInboundTopic", shared_inbound_topic_arn
            ).add_subscription(subscriptions.SqsSubscription(self.inbound_queue))
        if waba_id:
            WabaEventDestination(
                self,
                "WabaEventDestination",
                topic=self.inbound_topic,
                waba_id=waba_id,
                stage=stage,
            )

        self.inbound_fn = self._function(
            "InboundFunction",
            function_name=stage.res("inbound"),
            handler="oerf.platform.inbound.handler.handler",
            code=lambda_code,
            timeout=_INBOUND_TIMEOUT,
            memory_size=256,
            environment={
                "TENANT_TABLE_NAME": data_stack.tenant_table.table_name,
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
                "PLATFORM_TABLE_NAME": data_stack.platform_table.table_name,
                "EVIDENCE_BUCKET_NAME": data_stack.evidence_bucket.bucket_name,
                "STATE_MACHINE_ARN": data_stack.cold_chain_state_machine.state_machine_arn,
                "CHANNEL_ROUTER_FUNCTION_NAME": stage.res("channel-router"),
                "WA_PHONE_NUMBER_ID_PARAM": phone_param,
                "WHATSAPP_PHONE_NUMBER_ID": whatsapp_phone_number_id,
                "INBOUND_MEDIA_MAX_BYTES": str(10 * 1024 * 1024),
                "SANDBOX_JOIN_ENABLED": "false" if stage.is_main else "true",
                "AUDIENCE_JOIN_ENABLED": "false" if stage.is_main else "true",
                "LOG_LEVEL": "INFO",
            },
        )
        data_stack.routing_table.grant_read_write_data(self.inbound_fn)
        data_stack.incident_table.grant_read_write_data(self.inbound_fn)
        # Sandbox JOIN and audience JOIN DRIVER register contacts and sessions on
        # the tenant table (AUDIENCE#, CONTACT#, SHIPMENT# driver).
        data_stack.tenant_table.grant_read_write_data(self.inbound_fn)
        data_stack.platform_table.grant_read_data(self.inbound_fn)
        self.inbound_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[data_stack.evidence_bucket.arn_for_objects("tenants/*/inbound/*")],
            )
        )
        # Same phone-number-id ARN as SendWhatsAppMessage. Unset context keeps
        # Resource * and is recorded in iam-exceptions.md.
        self.inbound_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["social-messaging:GetWhatsAppMessageMedia"],
                resources=whatsapp_resources,
            )
        )
        self.inbound_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    (
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                        f"{phone_param}"
                    )
                ],
            )
        )
        # Inbound is the role that resumes a paused execution (ADR-028).
        self._grant_task_token(self.inbound_fn)
        # C17: the one-way reroute acknowledgement is sent through the channel
        # router after sender/correlation validation. It carries no task token;
        # keep the invoke grant scoped to this exact router function.
        self.inbound_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    self.channel_router_fn.function_arn,
                    f"{self.channel_router_fn.function_arn}:*",
                ],
            )
        )
        # ADR-019. StopExecution applies to an execution ARN, not the state
        # machine. The handler derives that ARN from STATE_MACHINE_ARN and the
        # execution name ingest used for StartExecution.
        data_stack.cold_chain_state_machine.grant_execution(self.inbound_fn, "states:StopExecution")
        self.inbound_fn.add_event_source(
            event_sources.SqsEventSource(
                self.inbound_queue,
                report_batch_item_failures=True,
            )
        )

        # ---------------------------------------------------------
        # 7. HTTP API. No routes.
        # ---------------------------------------------------------
        # The function stays so its name export survives this deploy.
        # Observability used to import it. F8 removes the function and the
        # export after main and dev have both deployed this release.
        # Desk reads and dashboard actions use the REST API.
        self.action_handler_fn = self._function(
            "ActionHandlerFunction",
            function_name=stage.res("action-handler"),
            handler="oerf.platform.api.action_handler.handler",
            code=lambda_code,
            timeout=Duration.seconds(15),
            environment={
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
            },
        )
        data_stack.incident_table.grant_read_write_data(self.action_handler_fn)
        data_stack.routing_table.grant_read_write_data(self.action_handler_fn)

        # The API stays so the stage still has an HTTP API id for the dev
        # boundary check. It has no routes, integration, or authorizer.
        self.http_api = apigwv2.HttpApi(
            self,
            "OerfHttpApi",
            api_name=stage.res("http-api"),
        )

        # ---------------------------------------------------------
        # 8. Ingest: sim.reefer TemperatureReading
        # ---------------------------------------------------------
        ingest_concurrency = _context_int(
            self, "ingest:reservedConcurrency", _DEFAULT_INGEST_CONCURRENCY
        )
        self.ingest_fn = self._function(
            "IngestFunction",
            function_name=stage.res("ingest"),
            handler="oerf.platform.ingest.handler.handler",
            code=lambda_code,
            timeout=Duration.seconds(30),
            reserved_concurrent_executions=ingest_concurrency,
            environment={
                "TENANT_TABLE_NAME": data_stack.tenant_table.table_name,
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
                "EVENT_BUS_NAME": data_stack.event_bus.event_bus_name,
                "STATE_MACHINE_ARN": data_stack.cold_chain_state_machine.state_machine_arn,
                "STATE_MACHINE_ARNS": _state_machine_arns_json(data_stack),
                "METRIC_NAMESPACE": stage.channels_namespace(),
                "LOG_LEVEL": "INFO",
            },
        )
        data_stack.tenant_table.grant_read_data(self.ingest_fn)
        # Incident ids are ADD on TENANT#{tid} / COUNTER#INCIDENT. This is the
        # only write on the tenant table. IAM cannot restrict the sort key.
        self.ingest_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:UpdateItem"],
                resources=[data_stack.tenant_table.table_arn],
            )
        )
        data_stack.routing_table.grant_read_data(self.ingest_fn)
        data_stack.incident_table.grant_read_write_data(self.ingest_fn)
        # Ingest is the only caller of StartExecution. Cancel rebuilds this name.
        data_stack.cold_chain_state_machine.grant_start_execution(self.ingest_fn)
        for domain, machine in data_stack.state_machines.items():
            if domain != COLD_CHAIN_DOMAIN:
                machine.grant_start_execution(self.ingest_fn)

        self.ingest_dlq = sqs.Queue(
            self,
            "IngestTargetDlq",
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            retention_period=Duration.days(14),
        )
        for signal in SIGNAL_REGISTRY:
            signal_rule = events.Rule(
                self,
                signal.rule_id,
                event_bus=data_stack.event_bus,
                event_pattern=events.EventPattern(
                    source=[signal.source],
                    detail_type=[signal.detail_type],
                ),
            )
            signal_rule.add_target(
                targets.LambdaFunction(
                    self.ingest_fn,
                    dead_letter_queue=self.ingest_dlq,
                    retry_attempts=2,
                    max_event_age=Duration.hours(1),
                )
            )

        # ---------------------------------------------------------
        # 9. AgentCore runtime (OERF-312). Off unless agentcore:enabled.
        # ---------------------------------------------------------
        # The image build needs Docker, so CI synth leaves this out.
        self.agent_runtime_arn = None
        if _context_enabled(self, "agentcore:enabled", default=False):
            agent = AgentCoreRuntime(
                self,
                "AgentCore",
                stage=stage,
                incident_table=data_stack.incident_table,
                tenant_table=data_stack.tenant_table,
                guardrail_resources=self.guardrail.apply_resources,
                guardrail_id=self.guardrail.guardrail_id,
                guardrail_version=self.guardrail.guardrail_version,
                model_id=bedrock_model_id,
            )
            self.agent_runtime_arn = agent.agent_runtime_arn
            # Export names cannot contain underscores. The env name stays
            # AGENT_RUNTIME_ARN; this export is the cross-stack form.
            # Exports are unique in the account, so dev gets a suffix.
            CfnOutput(
                self,
                "AgentRuntimeArn",
                value=agent.agent_runtime_arn,
                export_name=stage.export_name("AGENT-RUNTIME-ARN"),
            )
            # Dev does not create Transaction Search. Tracing still turns on.
            # Delivery waits only when this stack created the account config.
            if data_stack.transaction_search_config is not None:
                _trace_delivery_waits_for(agent.runtime, data_stack)

        # ---------------------------------------------------------
        # 10. Cold-chain step functions. Names are fixed so the data stack
        # can invoke them without a cross-stack reference.
        # ---------------------------------------------------------
        self._step_functions(data_stack, lambda_code)

        # ---------------------------------------------------------
        # Stack Outputs
        # ---------------------------------------------------------
        CfnOutput(self, "WebSocketApiUrl", value=self.ws_stage.url)
        CfnOutput(self, "HttpApiUrl", value=self.http_api.url or "")
        CfnOutput(self, "CognitoAppClientId", value=user_pool_client.user_pool_client_id)
        CfnOutput(self, "ChannelRouterArn", value=self.channel_router_fn.function_arn)
        CfnOutput(self, "InboundQueueUrl", value=self.inbound_queue.queue_url)
        CfnOutput(self, "EvidenceAnalyzerArn", value=self.evidence_analyzer_fn.function_arn)
        CfnOutput(self, "ReportGeneratorArn", value=self.report_generator_fn.function_arn)
        # Trace delivery in this stack needs Transaction Search from the data
        # stack. Table references usually create the same edge; add it if not.
        if data_stack not in self.dependencies:
            self.add_stack_dependency(data_stack)
        pin_source_account(self)
        if not stage.is_main:
            qualify_dev_names(self)

    def _step_functions(self, data_stack: OerfDataStack, code: lambda_.Code) -> None:
        """One function and one role per registered pack step."""

        # 30s stays under the 60s task timeout. 256 MiB covers the rules import.
        # Failure handlers do not read tenant config. Explicit construct ids
        # keep the existing cold-chain error alarm names stable.
        failure_ids = {
            "record_failure": "RecordFailureFunction",
            "escalate": "EscalateFunction",
            "cancel": "CancelFunction",
            "open": "OpenFunction",
            "approval": "ApprovalFunction",
            "secure_facility": "SecureFacilityFunction",
            "record_containment": "RecordContainmentFunction",
            "begin_disposition": "BeginDispositionFunction",
            "handle_reopen": "HandleReopenFunction",
            "generate_report": "GenerateReportFunction",
            "no_response": "NoResponseFunction",
        }
        failure_grants = {
            "record_failure": (False, False),
            "escalate": (True, False),
            "cancel": (True, True),
        }
        for domain in registered_domains():
            workflow = workflow_for(domain)
            names = step_function_names(workflow, self.stage)
            for step in workflow.steps:
                phase = step.phase
                function_name = names[phase]
                failure = phase in failure_grants
                if domain == COLD_CHAIN_DOMAIN:
                    construct_id = failure_ids.get(phase, f"{phase.capitalize()}Function")
                else:
                    construct_id = handler_construct_id(step.function)
                environment = {
                    "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                    "LOG_LEVEL": "INFO",
                }
                if not failure:
                    if phase != "note_send_issue":
                        environment["TENANT_TABLE_NAME"] = data_stack.tenant_table.table_name
                if phase == "generate_report":
                    environment["REPORT_BUCKET_NAME"] = data_stack.report_bucket.bucket_name
                function = self._function(
                    construct_id,
                    function_name=function_name,
                    handler=step.handler,
                    code=code,
                    timeout=Duration.seconds(step.timeout_seconds),
                    memory_size=256,
                    environment=environment,
                )
                if failure:
                    update, delete = failure_grants[phase]
                    self._grant_step_data(
                        function,
                        data_stack,
                        update=update,
                        delete=delete,
                        tenant=False,
                    )
                else:
                    access = (
                        workflow.runtime.data_access.get(step.key, frozenset())
                        if workflow.runtime is not None
                        else frozenset()
                    )
                    self._grant_step_data(
                        function,
                        data_stack,
                        update=phase not in _NO_UPDATE_PHASES,
                        delete=phase == "close",
                        tenant=phase != "note_send_issue",
                        query_tenant=phase == "diagnose" or "query_tenant" in access,
                        query_incident=phase == "verify" or "query_incident" in access,
                    )
                if phase == "generate_report":
                    self._grant_report_step(function, data_stack)
        self._engage_functions(data_stack, code)

    def _grant_step_data(
        self,
        function: lambda_.Function,
        data_stack: OerfDataStack,
        *,
        update: bool,
        delete: bool,
        tenant: bool = True,
        query_tenant: bool = False,
        query_incident: bool = False,
    ) -> None:
        """The actions ``run_step`` actually calls. No table-wide grant helper."""

        incident = data_stack.incident_table.table_arn
        reads = [incident]
        if tenant:
            reads.append(data_stack.tenant_table.table_arn)
        function.add_to_role_policy(
            iam.PolicyStatement(actions=["dynamodb:GetItem"], resources=reads)
        )
        function.add_to_role_policy(
            iam.PolicyStatement(actions=["dynamodb:PutItem"], resources=[incident])
        )
        if update:
            function.add_to_role_policy(
                iam.PolicyStatement(actions=["dynamodb:UpdateItem"], resources=[incident])
            )
        if delete:
            function.add_to_role_policy(
                iam.PolicyStatement(actions=["dynamodb:DeleteItem"], resources=[incident])
            )
        if query_tenant:
            function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:Query"],
                    resources=[data_stack.tenant_table.table_arn],
                )
            )
        if query_incident:
            function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:Query"],
                    resources=[incident],
                )
            )

    def _grant_report_step(
        self, function: lambda_.Function, data_stack: OerfDataStack
    ) -> None:
        """Report step reads incident rows and writes immutable report objects.

        The report generator queries the incident table for the META row, its
        ``EVT#`` timeline, and its ``READ#`` readings, then lists and writes the
        report bucket. It has no SES grant.
        """
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[data_stack.incident_table.table_arn],
            )
        )
        report_arn = data_stack.report_bucket.bucket_arn
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[report_arn],
            )
        )
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[f"{report_arn}/reports/*"],
            )
        )

    def _engage_functions(self, data_stack: OerfDataStack, code: lambda_.Code) -> None:
        """Cadence, lifecycle, and interpret. None of these roles send or resume a token.

        ``SendViaRouter`` invokes ``oerf-channel-router`` from the state machine.
        Lifecycle may expire waiting ENG/ADDR rows on exhaust. Interpret may
        read the tenant table for the confidence floor and the fault-code
        catalog. It cannot write that table.
        """

        self._function(
            "CadenceFunction",
            function_name=self.stage.res("engage-cadence"),
            handler="oerf.platform.cadence.engage.handler",
            code=code,
            timeout=Duration.seconds(30),
            memory_size=256,
            environment={"LOG_LEVEL": "INFO"},
        )
        lifecycle = self._function(
            "EngageLifecycleFunction",
            function_name=self.stage.res("engage-lifecycle"),
            handler="oerf.platform.cadence.engagement_lifecycle.handler",
            code=code,
            timeout=Duration.seconds(30),
            memory_size=256,
            environment={
                "LOG_LEVEL": "INFO",
                "INCIDENT_TABLE_NAME": data_stack.incident_table.table_name,
                "ROUTING_TABLE_NAME": data_stack.routing_table.table_name,
            },
        )
        # Expire reads and updates one ENG# row, queries its ENGREF pointers,
        # updates OUTMSG#, and deletes the ADDR row plus that pointer.
        # No PutItem, Scan, or BatchWriteItem, and no index ARN.
        incident = data_stack.incident_table.table_arn
        routing = data_stack.routing_table.table_arn
        lifecycle.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:UpdateItem"],
                resources=[incident],
            )
        )
        lifecycle.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query", "dynamodb:UpdateItem", "dynamodb:DeleteItem"],
                resources=[routing],
            )
        )
        shared = {
            "LOG_LEVEL": "INFO",
            "TENANT_TABLE_NAME": data_stack.tenant_table.table_name,
            "AGENTCORE_CONNECT_TIMEOUT": "1",
            "AGENTCORE_READ_TIMEOUT": "10",
            "AGENTCORE_MAX_ATTEMPTS": "2",
        }
        provider_raw = _context_str(self, "decision_model:provider", "").strip().casefold()
        if provider_raw and provider_raw not in {"none", "bedrock", "jev"}:
            raise ValueError(
                "decision_model:provider must be one of 'none', 'bedrock', or 'jev'"
            )
        allow_agentcore = self.agent_runtime_arn is not None and provider_raw != "none"
        environment = {**shared, "AGENTCORE_ENABLED": "false"}
        if allow_agentcore:
            environment = {
                **shared,
                "AGENTCORE_ENABLED": "true",
                "AGENT_RUNTIME_ARN": self.agent_runtime_arn,
            }
        if provider_raw:
            environment = {**environment, "DECISION_MODEL_PROVIDER": provider_raw}
        # Jev (ADR-043, J9) is an optional external provider, off by default.
        # With AgentCore also on, Interpret falls back to Bedrock when Jev fails
        # or is unsure. The key is a SecureString an operator puts at this path;
        # it is never in the template.
        jev_requested = (
            provider_raw == "jev"
            or (_context_enabled(self, "jev:enabled", default=False) and not provider_raw)
        )
        jev_key_param = None
        if jev_requested:
            jev_key_param = self.stage.ssm("jev/api-key")
            jev_env = {
                "JEV_API_KEY_PARAM": jev_key_param,
                "JEV_MODEL": _context_str(self, "jev:model", "jev-1.14.0").strip()
                or "jev-1.14.0",
                "JEV_TIMEOUT_SECONDS": "3",
                "METRIC_NAMESPACE": self.stage.channels_namespace(),
            }
            jev_endpoint = _context_str(self, "jev:endpoint", "").strip()
            if jev_endpoint:
                if not jev_endpoint.startswith("https://"):
                    raise ValueError("jev:endpoint must use https://")
                jev_env["JEV_ENDPOINT"] = jev_endpoint
            environment = {**environment, **jev_env}
        environment = _with_dev_name(
            self.stage,
            environment,
            "AGENT_SESSION_PREFIX",
            self.stage.res("interpret"),
        )
        interpret = self._function(
            "InterpretFunction",
            function_name=self.stage.res("engage-interpret"),
            handler="oerf.platform.cadence.interpret.handler",
            code=code,
            timeout=Duration.seconds(30),
            memory_size=256,
            environment=environment,
        )
        data_stack.tenant_table.grant_read_data(interpret)
        if jev_key_param is not None:
            # The ARN drops the leading slash. aws/ssm decrypts for GetParameter.
            interpret.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["ssm:GetParameter"],
                    resources=[
                        f"arn:aws:ssm:{self.region}:{self.account}:parameter{jev_key_param}"
                    ],
                )
            )
        if allow_agentcore:
            interpret.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["bedrock-agentcore:InvokeAgentRuntime"],
                    resources=[self.agent_runtime_arn],
                )
            )

    def _function(
        self,
        construct_id: str,
        *,
        function_name: str,
        handler: str,
        code: lambda_.Code,
        timeout: Duration,
        environment: dict[str, str],
        memory_size: int = 128,
        reserved_concurrent_executions: int | None = None,
    ) -> lambda_.Function:
        """One role, a 30-day log group, and active X-Ray tracing."""
        log_group = logs.LogGroup(
            self,
            f"{construct_id}LogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        role = iam.Role(
            self,
            f"{construct_id}Role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        log_group.grant_write(role)
        return lambda_.Function(
            self,
            construct_id,
            function_name=function_name,
            runtime=LAMBDA_RUNTIME,
            handler=handler,
            code=code,
            role=role,
            log_group=log_group,
            timeout=timeout,
            memory_size=memory_size,
            environment=environment,
            reserved_concurrent_executions=reserved_concurrent_executions,
            # tracing ACTIVE adds xray:PutTraceSegments and xray:PutTelemetryRecords
            # on Resource *. X-Ray rejects a resource ARN. See iam-exceptions.md.
            tracing=lambda_.Tracing.ACTIVE,
        )

    def _grant_task_token(self, fn: lambda_.Function) -> None:
        """Allow SendTaskSuccess. SendTaskFailure is not granted. Resource is ``*``."""
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=_TASK_TOKEN_ACTIONS,
                resources=["*"],
            )
        )
