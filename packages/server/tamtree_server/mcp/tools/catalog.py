"""Catalog tools: what can be built here (node types, credential types, templates)."""

from pydantic import BaseModel, Field

from tamtree_server.mcp.registry import Params, mcp_tool
from tamtree_server.v1.api import NodeTypesOut
from tamtree_server.v1.authoring import (
    CredentialTypesOut,
    NodeTypeDetailOut,
    TemplatePageOut,
)


class SearchNodesIn(BaseModel):
    query: str = Field(
        default="",
        description="Words to match against node type, name, category and description. "
        "Empty lists every node type.",
    )


@mcp_tool(
    "catalog_search_nodes",
    route=("GET", "/v1/node-types"),
    scope="read:workspace",
    input=SearchNodesIn,
    output=NodeTypesOut,
    read_only=True,
)
def catalog_search_nodes(args: SearchNodesIn) -> Params:
    """Search the node types installed in this workspace. Returns each type's
    name, version and one-line summary; read one with `catalog_get_node` before
    putting it in a flow."""
    return {"q": args.query}


class GetNodeIn(BaseModel):
    type: str = Field(description="The node type, e.g. `tamtree.llm_chat`.")


@mcp_tool(
    "catalog_get_node",
    route=("GET", "/v1/node-types/{node_type}"),
    scope="read:workspace",
    input=GetNodeIn,
    output=NodeTypeDetailOut,
    read_only=True,
)
def catalog_get_node(args: GetNodeIn) -> Params:
    """A node type's full manifest: its params (names, types, defaults,
    required), input and output ports, the credential it takes, and whether it
    has side effects (`side_effecting`)."""
    return {"node_type": args.type}


class NoArgs(BaseModel):
    pass


@mcp_tool(
    "catalog_list_credential_types",
    route=("GET", "/v1/credential-types"),
    scope="read:workspace",
    input=NoArgs,
    output=CredentialTypesOut,
    read_only=True,
)
def catalog_list_credential_types(args: NoArgs) -> Params:
    """The credential types this instance supports, with their field names and
    setup steps (never values)."""
    return args


class TemplatesListIn(BaseModel):
    query: str = Field(default="", description="Words to match; empty lists every template.")


@mcp_tool(
    "templates_list",
    route=("GET", "/v1/templates"),
    scope="read:workspace",
    input=TemplatesListIn,
    output=TemplatePageOut,
    read_only=True,
)
def templates_list(args: TemplatesListIn) -> Params:
    """Search the template catalog (bundled gallery, this workspace's published
    templates, enabled registry tiers). Install one with `templates_install`."""
    return {"q": args.query}
