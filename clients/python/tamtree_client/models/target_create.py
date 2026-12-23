from collections.abc import Mapping
from typing import Any, TypeVar, Union

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.target_create_kind import TargetCreateKind
from ..models.target_create_method import TargetCreateMethod
from ..types import UNSET, Unset

T = TypeVar("T", bound="TargetCreate")


@_attrs_define
class TargetCreate:
    """
    Attributes:
        kind (TargetCreateKind):
        method (TargetCreateMethod):
        value (str):
        include_subdomains (Union[Unset, bool]):  Default: False.
    """

    kind: TargetCreateKind
    method: TargetCreateMethod
    value: str
    include_subdomains: Union[Unset, bool] = False
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        kind = self.kind.value

        method = self.method.value

        value = self.value

        include_subdomains = self.include_subdomains

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "kind": kind,
                "method": method,
                "value": value,
            }
        )
        if include_subdomains is not UNSET:
            field_dict["include_subdomains"] = include_subdomains

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        kind = TargetCreateKind(d.pop("kind"))

        method = TargetCreateMethod(d.pop("method"))

        value = d.pop("value")

        include_subdomains = d.pop("include_subdomains", UNSET)

        target_create = cls(
            kind=kind,
            method=method,
            value=value,
            include_subdomains=include_subdomains,
        )

        target_create.additional_properties = d
        return target_create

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
