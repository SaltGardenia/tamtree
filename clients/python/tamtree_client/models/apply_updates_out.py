from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.applied_update import AppliedUpdate
    from ..models.skipped_update import SkippedUpdate


T = TypeVar("T", bound="ApplyUpdatesOut")


@_attrs_define
class ApplyUpdatesOut:
    """
    Attributes:
        applied (list['AppliedUpdate']):
        skipped (list['SkippedUpdate']):
    """

    applied: list["AppliedUpdate"]
    skipped: list["SkippedUpdate"]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        applied = []
        for applied_item_data in self.applied:
            applied_item = applied_item_data.to_dict()
            applied.append(applied_item)

        skipped = []
        for skipped_item_data in self.skipped:
            skipped_item = skipped_item_data.to_dict()
            skipped.append(skipped_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "applied": applied,
                "skipped": skipped,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.applied_update import AppliedUpdate
        from ..models.skipped_update import SkippedUpdate

        d = dict(src_dict)
        applied = []
        _applied = d.pop("applied")
        for applied_item_data in _applied:
            applied_item = AppliedUpdate.from_dict(applied_item_data)

            applied.append(applied_item)

        skipped = []
        _skipped = d.pop("skipped")
        for skipped_item_data in _skipped:
            skipped_item = SkippedUpdate.from_dict(skipped_item_data)

            skipped.append(skipped_item)

        apply_updates_out = cls(
            applied=applied,
            skipped=skipped,
        )

        apply_updates_out.additional_properties = d
        return apply_updates_out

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
