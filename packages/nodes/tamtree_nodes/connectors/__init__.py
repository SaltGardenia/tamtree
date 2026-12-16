"""Launch connectors."""

from tamtree_plugin_sdk import Node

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

CONNECTOR_NODES: list[Node] = [
    SlackPostMessageNode(),
    GitHubCreateIssueNode(),
    TelegramSendMessageNode(),
    NotionCreatePageNode(),
    GoogleSheetsAppendNode(),
    GmailSendNode(),
    S3PutObjectNode(),
    S3GetObjectNode(),
    S3ListObjectsNode(),
    S3CreateSignedUrlNode(),
    PostgresQueryNode(),
]

__all__ = ["CONNECTOR_NODES"]
