from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="AssistantPatch")


@_attrs_define
class AssistantPatch:
    """
    Attributes:
        agent_ids (Union[None, Unset, list[str]]):
        all_agents (Union[Unset, bool]):  Default: False.
        all_flows (Union[Unset, bool]):  Default: False.
        instructions (Union[None, Unset, str]):
        model_profile (Union[None, Unset, str]):
        model_tier (Union[None, Unset, str]):
        tool_ids (Union[None, Unset, list[str]]):
    """

    agent_ids: Union[None, Unset, list[str]] = UNSET
    all_agents: Union[Unset, bool] = False
    all_flows: Union[Unset, bool] = False
    instructions: Union[None, Unset, str] = UNSET
    model_profile: Union[None, Unset, str] = UNSET
    model_tier: Union[None, Unset, str] = UNSET
    tool_ids: Union[None, Unset, list[str]] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        agent_ids: Union[None, Unset, list[str]]
        if isinstance(self.agent_ids, Unset):
            agent_ids = UNSET
        elif isinstance(self.agent_ids, list):
            agent_ids = self.agent_ids

        else:
            agent_ids = self.agent_ids

        all_agents = self.all_agents

        all_flows = self.all_flows

        instructions: Union[None, Unset, str]
        if isinstance(self.instructions, Unset):
            instructions = UNSET
        else:
            instructions = self.instructions

        model_profile: Union[None, Unset, str]
        if isinstance(self.model_profile, Unset):
            model_profile = UNSET
        else:
            model_profile = self.model_profile

        model_tier: Union[None, Unset, str]
        if isinstance(self.model_tier, Unset):
            model_tier = UNSET
        else:
            model_tier = self.model_tier

        tool_ids: Union[None, Unset, list[str]]
        if isinstance(self.tool_ids, Unset):
            tool_ids = UNSET
        elif isinstance(self.tool_ids, list):
            tool_ids = self.tool_ids

        else:
            tool_ids = self.tool_ids

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if agent_ids is not UNSET:
            field_dict["agent_ids"] = agent_ids
        if all_agents is not UNSET:
            field_dict["all_agents"] = all_agents
        if all_flows is not UNSET:
            field_dict["all_flows"] = all_flows
        if instructions is not UNSET:
            field_dict["instructions"] = instructions
        if model_profile is not UNSET:
            field_dict["model_profile"] = model_profile
        if model_tier is not UNSET:
            field_dict["model_tier"] = model_tier
        if tool_ids is not UNSET:
            field_dict["tool_ids"] = tool_ids

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_agent_ids(data: object) -> Union[None, Unset, list[str]]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                agent_ids_type_0 = cast(list[str], data)

                return agent_ids_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, list[str]], data)

        agent_ids = _parse_agent_ids(d.pop("agent_ids", UNSET))

        all_agents = d.pop("all_agents", UNSET)

        all_flows = d.pop("all_flows", UNSET)

        def _parse_instructions(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        instructions = _parse_instructions(d.pop("instructions", UNSET))

        def _parse_model_profile(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        model_profile = _parse_model_profile(d.pop("model_profile", UNSET))

        def _parse_model_tier(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        model_tier = _parse_model_tier(d.pop("model_tier", UNSET))

        def _parse_tool_ids(data: object) -> Union[None, Unset, list[str]]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                tool_ids_type_0 = cast(list[str], data)

                return tool_ids_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, list[str]], data)

        tool_ids = _parse_tool_ids(d.pop("tool_ids", UNSET))

        assistant_patch = cls(
            agent_ids=agent_ids,
            all_agents=all_agents,
            all_flows=all_flows,
            instructions=instructions,
            model_profile=model_profile,
            model_tier=model_tier,
            tool_ids=tool_ids,
        )

        assistant_patch.additional_properties = d
        return assistant_patch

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
