from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="TemplateUpdateResult")


@_attrs_define
class TemplateUpdateResult:
    """
    Attributes:
        action (str):
        flow_id (str):
        install_id (Union[None, Unset, str]):
    """

    action: str
    flow_id: str
    install_id: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        action = self.action

        flow_id = self.flow_id

        install_id: Union[None, Unset, str]
        if isinstance(self.install_id, Unset):
            install_id = UNSET
        else:
            install_id = self.install_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "action": action,
                "flow_id": flow_id,
            }
        )
        if install_id is not UNSET:
            field_dict["install_id"] = install_id

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        action = d.pop("action")

        flow_id = d.pop("flow_id")

        def _parse_install_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        install_id = _parse_install_id(d.pop("install_id", UNSET))

        template_update_result = cls(
            action=action,
            flow_id=flow_id,
            install_id=install_id,
        )

        template_update_result.additional_properties = d
        return template_update_result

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
