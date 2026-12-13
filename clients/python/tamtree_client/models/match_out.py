from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.match_out_reason import MatchOutReason
from ..models.match_out_strength import MatchOutStrength
from ..types import UNSET, Unset

T = TypeVar("T", bound="MatchOut")


@_attrs_define
class MatchOut:
    """Whether the search found something that answers the question
    (journey review #1); see `knowledge_match`.

        Attributes:
            reason (MatchOutReason):
            strength (MatchOutStrength):
            floor (Union[None, Unset, float]):
            meaning (Union[None, Unset, float]):
            shared_words (Union[None, Unset, float]):
    """

    reason: MatchOutReason
    strength: MatchOutStrength
    floor: Union[None, Unset, float] = UNSET
    meaning: Union[None, Unset, float] = UNSET
    shared_words: Union[None, Unset, float] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        reason = self.reason.value

        strength = self.strength.value

        floor: Union[None, Unset, float]
        if isinstance(self.floor, Unset):
            floor = UNSET
        else:
            floor = self.floor

        meaning: Union[None, Unset, float]
        if isinstance(self.meaning, Unset):
            meaning = UNSET
        else:
            meaning = self.meaning

        shared_words: Union[None, Unset, float]
        if isinstance(self.shared_words, Unset):
            shared_words = UNSET
        else:
            shared_words = self.shared_words

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "reason": reason,
                "strength": strength,
            }
        )
        if floor is not UNSET:
            field_dict["floor"] = floor
        if meaning is not UNSET:
            field_dict["meaning"] = meaning
        if shared_words is not UNSET:
            field_dict["shared_words"] = shared_words

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        reason = MatchOutReason(d.pop("reason"))

        strength = MatchOutStrength(d.pop("strength"))

        def _parse_floor(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        floor = _parse_floor(d.pop("floor", UNSET))

        def _parse_meaning(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        meaning = _parse_meaning(d.pop("meaning", UNSET))

        def _parse_shared_words(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        shared_words = _parse_shared_words(d.pop("shared_words", UNSET))

        match_out = cls(
            reason=reason,
            strength=strength,
            floor=floor,
            meaning=meaning,
            shared_words=shared_words,
        )

        match_out.additional_properties = d
        return match_out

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
