from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="AssistantEvalRunIn")


@_attrs_define
class AssistantEvalRunIn:
    """
    Attributes:
        suite_id (str):
        case_ids (Union[None, Unset, list[str]]):
    """

    suite_id: str
    case_ids: Union[None, Unset, list[str]] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        suite_id = self.suite_id

        case_ids: Union[None, Unset, list[str]]
        if isinstance(self.case_ids, Unset):
            case_ids = UNSET
        elif isinstance(self.case_ids, list):
            case_ids = self.case_ids

        else:
            case_ids = self.case_ids

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "suite_id": suite_id,
            }
        )
        if case_ids is not UNSET:
            field_dict["case_ids"] = case_ids

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        suite_id = d.pop("suite_id")

        def _parse_case_ids(data: object) -> Union[None, Unset, list[str]]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                case_ids_type_0 = cast(list[str], data)

                return case_ids_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, list[str]], data)

        case_ids = _parse_case_ids(d.pop("case_ids", UNSET))

        assistant_eval_run_in = cls(
            suite_id=suite_id,
            case_ids=case_ids,
        )

        assistant_eval_run_in.additional_properties = d
        return assistant_eval_run_in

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
