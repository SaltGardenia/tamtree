"""Tamtree built-in nodes — a first-party plugin: everything here
registers through the same `tamtree.nodes` / `tamtree.tools` entry points
any third-party plugin would use."""

from tamtree_plugin_sdk import Node, ToolRuntime

from tamtree_nodes.app_node import AppNode
from tamtree_nodes.assets import ListAssetsNode, LoadAssetNode, SaveAssetNode
from tamtree_nodes.cloud_function import CloudFunctionNode
from tamtree_nodes.code import CodeNode, SubprocessToolRuntime
from tamtree_nodes.connectors import CONNECTOR_NODES
from tamtree_nodes.connectors.launch import (
    GitHubCreateIssueNode,
    GmailSendNode,
    GoogleSheetsAppendNode,
    NotionCreatePageNode,
    PostgresQueryNode,
    S3CreateSignedUrlNode,
    S3GetObjectNode,
    S3ListObjectsNode,
    S3PutObjectNode,
    SlackPostMessageNode,
    TelegramSendMessageNode,
)
from tamtree_nodes.curated import CuratedCliToolRuntime
from tamtree_nodes.data import (
    AddToDigestNode,
    AggregateNode,
    SetVariableNode,
    SortNode,
    SplitOutNode,
)
from tamtree_nodes.http import HttpRequestNode
from tamtree_nodes.knowledge_node import CheckNode, RetrieveNode
from tamtree_nodes.media import MediaNode
from tamtree_nodes.rag import KnowledgeChunkNode, KnowledgeSearchNode, KnowledgeUpsertNode
from tamtree_nodes.records import (
    AddRecordNode,
    FindRecordsNode,
    RecordTriggerNode,
    TakeNextRecordNode,
    UpdateRecordNode,
)
from tamtree_nodes.triggers import DigestTriggerNode, PollTriggerNode
from tamtree_nodes.utility import (
    ApprovalNode,
    CrewNode,
    ErrorTriggerNode,
    FilterNode,
    IfNode,
    LoopNode,
    ManualTriggerNode,
    MergeNode,
    NoOpNode,
    RespondToWebhookNode,
    ReturnNode,
    ScheduleTriggerNode,
    SetNode,
    SubworkflowNode,
    SubworkflowTriggerNode,
    SwitchNode,
    WaitNode,
    WebhookTriggerNode,
)

__version__ = "0.1.0.dev0"

UtilityNode = (
    ManualTriggerNode
    | NoOpNode
    | SetNode
    | IfNode
    | SwitchNode
    | MergeNode
    | FilterNode
    | AggregateNode
    | SetVariableNode
    | SortNode
    | SplitOutNode
    | RetrieveNode
    | CheckNode
    | WaitNode
    | ApprovalNode
    | CrewNode
    | LoopNode
    | SubworkflowNode
    | SubworkflowTriggerNode
    | ErrorTriggerNode
    | WebhookTriggerNode
    | RespondToWebhookNode
    | ReturnNode
    | ScheduleTriggerNode
    | CodeNode
    | HttpRequestNode
    | MediaNode
    | PollTriggerNode
    | DigestTriggerNode
    | AddToDigestNode
    | KnowledgeSearchNode
    | KnowledgeUpsertNode
    | KnowledgeChunkNode
    | SlackPostMessageNode
    | GitHubCreateIssueNode
    | TelegramSendMessageNode
    | NotionCreatePageNode
    | GoogleSheetsAppendNode
    | GmailSendNode
    | S3PutObjectNode
    | S3GetObjectNode
    | S3ListObjectsNode
    | S3CreateSignedUrlNode
    | PostgresQueryNode
    | SaveAssetNode
    | LoadAssetNode
    | ListAssetsNode
)

# `tamtree.nodes` entry-point target: the registry registers each instance
# under its `name` attribute.
UTILITY_NODES: list[Node] = [
    ManualTriggerNode(),
    NoOpNode(),
    SetNode(),
    IfNode(),
    SwitchNode(),
    MergeNode(),
    FilterNode(),
    AggregateNode(),
    SetVariableNode(),
    SortNode(),
    SplitOutNode(),
    RetrieveNode(),
    CheckNode(),
    WaitNode(),
    ApprovalNode(),
    CrewNode(),
    LoopNode(),
    SubworkflowNode(),
    SubworkflowTriggerNode(),
    ErrorTriggerNode(),
    WebhookTriggerNode(),
    RespondToWebhookNode(),
    ReturnNode(),
    ScheduleTriggerNode(),
    CodeNode(),
    AppNode(),
    CloudFunctionNode(),
    HttpRequestNode(),
    MediaNode(),
    PollTriggerNode(),
    DigestTriggerNode(),
    AddToDigestNode(),
    KnowledgeSearchNode(),
    KnowledgeUpsertNode(),
    KnowledgeChunkNode(),
    SaveAssetNode(),
    LoadAssetNode(),
    ListAssetsNode(),
    FindRecordsNode(),
    TakeNextRecordNode(),
    UpdateRecordNode(),
    AddRecordNode(),
    RecordTriggerNode(),
    *CONNECTOR_NODES,
]

# `tamtree.tools` entry-point target. Both runtimes carry their own `name`
# (`subprocess`, `curated`), so one entry point registers both under the right
# key — and the curated one arrives with an empty backend map that the host
# fills from `registry.curated_backends()`.
TOOL_RUNTIMES: list[type[ToolRuntime]] = [SubprocessToolRuntime, CuratedCliToolRuntime]

__all__ = [
    "CONNECTOR_NODES",
    "TOOL_RUNTIMES",
    "UTILITY_NODES",
    "AddRecordNode",
    "AddToDigestNode",
    "AggregateNode",
    "AppNode",
    "ApprovalNode",
    "CheckNode",
    "CloudFunctionNode",
    "CodeNode",
    "CrewNode",
    "CuratedCliToolRuntime",
    "DigestTriggerNode",
    "ErrorTriggerNode",
    "FilterNode",
    "FindRecordsNode",
    "HttpRequestNode",
    "IfNode",
    "KnowledgeChunkNode",
    "KnowledgeSearchNode",
    "KnowledgeUpsertNode",
    "ListAssetsNode",
    "LoadAssetNode",
    "LoopNode",
    "ManualTriggerNode",
    "MediaNode",
    "MergeNode",
    "NoOpNode",
    "PollTriggerNode",
    "RecordTriggerNode",
    "RespondToWebhookNode",
    "RetrieveNode",
    "ReturnNode",
    "SaveAssetNode",
    "ScheduleTriggerNode",
    "SetNode",
    "SetVariableNode",
    "SortNode",
    "SplitOutNode",
    "SubprocessToolRuntime",
    "SubworkflowNode",
    "SubworkflowTriggerNode",
    "SwitchNode",
    "TakeNextRecordNode",
    "UpdateRecordNode",
    "WaitNode",
    "WebhookTriggerNode",
]
