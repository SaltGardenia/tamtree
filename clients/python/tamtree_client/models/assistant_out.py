from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.roster_agent import RosterAgent
    from ..models.roster_flow import RosterFlow


T = TypeVar("T", bound="AssistantOut")


@_attrs_define
class AssistantOut:
    """
    Attributes:
        agent_ids (Union[None, list[str]]):
        agents (list['RosterAgent']):
        flow_id (str):
        flows (list['RosterFlow']):
        id (str):
        instructions (str):
        model_profile (Union[None, str]):
        model_tier (Union[None, str]):
        tool_ids (Union[None, list[str]]):
    """

    agent_ids: Union[None, list[str]]
    agents: list["RosterAgent"]
    flow_id: str
    flows: list["RosterFlow"]
    id: str
    instructions: str
    model_profile: Union[None, str]
    model_tier: Union[None, str]
    tool_ids: Union[None, list[str]]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        agent_ids: Union[None, list[str]]
        if isinstance(self.agent_ids, list):
            agent_ids = self.agent_ids

        else:
            agent_ids = self.agent_ids

        agents = []
        for agents_item_data in self.agents:
            agents_item = agents_item_data.to_dict()
            agents.append(agents_item)

        flow_id = self.flow_id

        flows = []
        for flows_item_data in self.flows:
            flows_item = flows_item_data.to_dict()
            flows.append(flows_item)

        id = self.id

        instructions = self.instructions

        model_profile: Union[None, str]
        model_profile = self.model_profile

        model_tier: Union[None, str]
        model_tier = self.model_tier

        tool_ids: Union[None, list[str]]
        if isinstance(self.tool_ids, list):
            tool_ids = self.tool_ids

        else:
            tool_ids = self.tool_ids

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "agent_ids": agent_ids,
                "agents": agents,
                "flow_id": flow_id,
                "flows": flows,
                "id": id,
                "instructions": instructions,
                "model_profile": model_profile,
                "model_tier": model_tier,
                "tool_ids": tool_ids,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.roster_agent import RosterAgent
        from ..models.roster_flow import RosterFlow

        d = dict(src_dict)

        def _parse_agent_ids(data: object) -> Union[None, list[str]]:
            if data is None:
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                agent_ids_type_0 = cast(list[str], data)

                return agent_ids_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, list[str]], data)

        agent_ids = _parse_agent_ids(d.pop("agent_ids"))

        agents = []
        _agents = d.pop("agents")
        for agents_item_data in _agents:
            agents_item = RosterAgent.from_dict(agents_item_data)

            agents.append(agents_item)

        flow_id = d.pop("flow_id")

        flows = []
        _flows = d.pop("flows")
        for flows_item_data in _flows:
            flows_item = RosterFlow.from_dict(flows_item_data)

            flows.append(flows_item)

        id = d.pop("id")

        instructions = d.pop("instructions")

        def _parse_model_profile(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        model_profile = _parse_model_profile(d.pop("model_profile"))

        def _parse_model_tier(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        model_tier = _parse_model_tier(d.pop("model_tier"))

        def _parse_tool_ids(data: object) -> Union[None, list[str]]:
            if data is None:
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                tool_ids_type_0 = cast(list[str], data)

                return tool_ids_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, list[str]], data)

        tool_ids = _parse_tool_ids(d.pop("tool_ids"))

        assistant_out = cls(
            agent_ids=agent_ids,
            agents=agents,
            flow_id=flow_id,
            flows=flows,
            id=id,
            instructions=instructions,
            model_profile=model_profile,
            model_tier=model_tier,
            tool_ids=tool_ids,
        )

        assistant_out.additional_properties = d
        return assistant_out

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
