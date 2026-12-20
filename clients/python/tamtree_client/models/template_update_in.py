from collections.abc import Mapping
from typing import Any, TypeVar, Union

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.template_update_in_action import TemplateUpdateInAction
from ..types import UNSET, Unset

T = TypeVar("T", bound="TemplateUpdateIn")


@_attrs_define
class TemplateUpdateIn:
    """
    Attributes:
        action (TemplateUpdateInAction):
        version (str):
        acknowledged_grants (Union[Unset, bool]):  Default: False.
    """

    action: TemplateUpdateInAction
    version: str
    acknowledged_grants: Union[Unset, bool] = False
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        action = self.action.value

        version = self.version

        acknowledged_grants = self.acknowledged_grants

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "action": action,
                "version": version,
            }
        )
        if acknowledged_grants is not UNSET:
            field_dict["acknowledged_grants"] = acknowledged_grants

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        action = TemplateUpdateInAction(d.pop("action"))

        version = d.pop("version")

        acknowledged_grants = d.pop("acknowledged_grants", UNSET)

        template_update_in = cls(
            action=action,
            version=version,
            acknowledged_grants=acknowledged_grants,
        )

        template_update_in.additional_properties = d
        return template_update_in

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
