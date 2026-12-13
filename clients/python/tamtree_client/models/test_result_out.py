from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.test_result_out_match import TestResultOutMatch
from ..types import UNSET, Unset

T = TypeVar("T", bound="TestResultOut")


@_attrs_define
class TestResultOut:
    """
    Attributes:
        question_id (str):
        rank (Union[None, int]):
        match (Union[Unset, TestResultOutMatch]):  Default: TestResultOutMatch.UNKNOWN.
    """

    question_id: str
    rank: Union[None, int]
    match: Union[Unset, TestResultOutMatch] = TestResultOutMatch.UNKNOWN
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        question_id = self.question_id

        rank: Union[None, int]
        rank = self.rank

        match: Union[Unset, str] = UNSET
        if not isinstance(self.match, Unset):
            match = self.match.value

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "question_id": question_id,
                "rank": rank,
            }
        )
        if match is not UNSET:
            field_dict["match"] = match

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        question_id = d.pop("question_id")

        def _parse_rank(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        rank = _parse_rank(d.pop("rank"))

        _match = d.pop("match", UNSET)
        match: Union[Unset, TestResultOutMatch]
        if isinstance(_match, Unset):
            match = UNSET
        else:
            match = TestResultOutMatch(_match)

        test_result_out = cls(
            question_id=question_id,
            rank=rank,
            match=match,
        )

        test_result_out.additional_properties = d
        return test_result_out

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
