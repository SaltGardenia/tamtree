from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.agent_usage_reference_role import AgentUsageReferenceRole
from ..types import UNSET, Unset

T = TypeVar("T", bound="AgentUsageReference")


@_attrs_define
class AgentUsageReference:
    """One place a workflow names the agent, and the sections it changes
    there (`tamtree_ai.crew.agent_overrides.OVERRIDE_SECTIONS` ids).

        Attributes:
            role (AgentUsageReferenceRole):
            member_name (Union[None, Unset, str]):
            overridden (Union[Unset, list[str]]):
    """

    role: AgentUsageReferenceRole
    member_name: Union[None, Unset, str] = UNSET
    overridden: Union[Unset, list[str]] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        role = self.role.value

        member_name: Union[None, Unset, str]
        if isinstance(self.member_name, Unset):
            member_name = UNSET
        else:
            member_name = self.member_name

        overridden: Union[Unset, list[str]] = UNSET
        if not isinstance(self.overridden, Unset):
            overridden = self.overridden

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "role": role,
            }
        )
        if member_name is not UNSET:
            field_dict["member_name"] = member_name
        if overridden is not UNSET:
            field_dict["overridden"] = overridden

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        role = AgentUsageReferenceRole(d.pop("role"))

        def _parse_member_name(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        member_name = _parse_member_name(d.pop("member_name", UNSET))

        overridden = cast(list[str], d.pop("overridden", UNSET))

        agent_usage_reference = cls(
            role=role,
            member_name=member_name,
            overridden=overridden,
        )

        agent_usage_reference.additional_properties = d
        return agent_usage_reference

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
