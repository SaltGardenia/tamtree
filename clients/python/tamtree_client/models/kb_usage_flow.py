from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="KbUsageFlow")


@_attrs_define
class KbUsageFlow:
    """
    Attributes:
        flow_type (str):
        id (str):
        name (str):
        via_agent (Union[None, Unset, str]):
    """

    flow_type: str
    id: str
    name: str
    via_agent: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        flow_type = self.flow_type

        id = self.id

        name = self.name

        via_agent: Union[None, Unset, str]
        if isinstance(self.via_agent, Unset):
            via_agent = UNSET
        else:
            via_agent = self.via_agent

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "flow_type": flow_type,
                "id": id,
                "name": name,
            }
        )
        if via_agent is not UNSET:
            field_dict["via_agent"] = via_agent

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        flow_type = d.pop("flow_type")

        id = d.pop("id")

        name = d.pop("name")

        def _parse_via_agent(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        via_agent = _parse_via_agent(d.pop("via_agent", UNSET))

        kb_usage_flow = cls(
            flow_type=flow_type,
            id=id,
            name=name,
            via_agent=via_agent,
        )

        kb_usage_flow.additional_properties = d
        return kb_usage_flow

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
