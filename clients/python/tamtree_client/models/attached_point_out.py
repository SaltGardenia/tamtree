from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.attached_point_out_metadata import AttachedPointOutMetadata


T = TypeVar("T", bound="AttachedPointOut")


@_attrs_define
class AttachedPointOut:
    """One point of an attached collection, read through its mapping.

    Attributes:
        document_id (str):
        id (str):
        metadata (AttachedPointOutMetadata):
        text (str):
    """

    document_id: str
    id: str
    metadata: "AttachedPointOutMetadata"
    text: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        document_id = self.document_id

        id = self.id

        metadata = self.metadata.to_dict()

        text = self.text

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "document_id": document_id,
                "id": id,
                "metadata": metadata,
                "text": text,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.attached_point_out_metadata import AttachedPointOutMetadata

        d = dict(src_dict)
        document_id = d.pop("document_id")

        id = d.pop("id")

        metadata = AttachedPointOutMetadata.from_dict(d.pop("metadata"))

        text = d.pop("text")

        attached_point_out = cls(
            document_id=document_id,
            id=id,
            metadata=metadata,
            text=text,
        )

        attached_point_out.additional_properties = d
        return attached_point_out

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
