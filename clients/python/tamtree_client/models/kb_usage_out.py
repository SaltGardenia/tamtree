from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.kb_usage_flow import KbUsageFlow
    from ..models.kb_usage_item import KbUsageItem


T = TypeVar("T", bound="KbUsageOut")


@_attrs_define
class KbUsageOut:
    """5.5: what uses this knowledge base right now: agents whose current
    version attaches it, and the crews and workflows whose live graph runs
    one of those agents or searches or writes it in a step of their own.
    Drafts are left out, as the agent page's usage leaves them out.

        Attributes:
            agents (list['KbUsageItem']):
            flows (list['KbUsageFlow']):
    """

    agents: list["KbUsageItem"]
    flows: list["KbUsageFlow"]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        agents = []
        for agents_item_data in self.agents:
            agents_item = agents_item_data.to_dict()
            agents.append(agents_item)

        flows = []
        for flows_item_data in self.flows:
            flows_item = flows_item_data.to_dict()
            flows.append(flows_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "agents": agents,
                "flows": flows,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.kb_usage_flow import KbUsageFlow
        from ..models.kb_usage_item import KbUsageItem

        d = dict(src_dict)
        agents = []
        _agents = d.pop("agents")
        for agents_item_data in _agents:
            agents_item = KbUsageItem.from_dict(agents_item_data)

            agents.append(agents_item)

        flows = []
        _flows = d.pop("flows")
        for flows_item_data in _flows:
            flows_item = KbUsageFlow.from_dict(flows_item_data)

            flows.append(flows_item)

        kb_usage_out = cls(
            agents=agents,
            flows=flows,
        )

        kb_usage_out.additional_properties = d
        return kb_usage_out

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
