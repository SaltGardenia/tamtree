from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.applied_update_publish_errors import AppliedUpdatePublishErrors


T = TypeVar("T", bound="AppliedUpdate")


@_attrs_define
class AppliedUpdate:
    """
    Attributes:
        flow_ids (list[str]):
        package (str):
        published (list[str]):
        version (str):
        publish_errors (Union[Unset, AppliedUpdatePublishErrors]):
    """

    flow_ids: list[str]
    package: str
    published: list[str]
    version: str
    publish_errors: Union[Unset, "AppliedUpdatePublishErrors"] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        flow_ids = self.flow_ids

        package = self.package

        published = self.published

        version = self.version

        publish_errors: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.publish_errors, Unset):
            publish_errors = self.publish_errors.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "flow_ids": flow_ids,
                "package": package,
                "published": published,
                "version": version,
            }
        )
        if publish_errors is not UNSET:
            field_dict["publish_errors"] = publish_errors

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.applied_update_publish_errors import AppliedUpdatePublishErrors

        d = dict(src_dict)
        flow_ids = cast(list[str], d.pop("flow_ids"))

        package = d.pop("package")

        published = cast(list[str], d.pop("published"))

        version = d.pop("version")

        _publish_errors = d.pop("publish_errors", UNSET)
        publish_errors: Union[Unset, AppliedUpdatePublishErrors]
        if isinstance(_publish_errors, Unset):
            publish_errors = UNSET
        else:
            publish_errors = AppliedUpdatePublishErrors.from_dict(_publish_errors)

        applied_update = cls(
            flow_ids=flow_ids,
            package=package,
            published=published,
            version=version,
            publish_errors=publish_errors,
        )

        applied_update.additional_properties = d
        return applied_update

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
