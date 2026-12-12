import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..models.studio_transcript_entry_kind import StudioTranscriptEntryKind
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.studio_transcript_entry_citations_type_0_item import StudioTranscriptEntryCitationsType0Item


T = TypeVar("T", bound="StudioTranscriptEntry")


@_attrs_define
class StudioTranscriptEntry:
    """One line of a conversation's transcript (A7), tagged with the turn it
    belongs to. `user` is a person's message (`human_message`, so an approval
    verdict sets `decision`); `question` is the crew asking, mid-turn
    (`awaiting_human`, `question_kind` input or approval); `answer` is the
    turn's output; `error` is how a failed turn broke; `notice` is any other
    ending (a cancel). `seq` orders entries within a turn and is null on the
    ending, which always comes last.

        Attributes:
            kind (StudioTranscriptEntryKind):
            run_id (str):
            text (str):
            turn (int):
            citations (Union[None, Unset, list['StudioTranscriptEntryCitationsType0Item']]):
            created_at (Union[None, Unset, datetime.datetime]):
            decision (Union[None, Unset, str]):
            question_kind (Union[None, Unset, str]):
            seq (Union[None, Unset, int]):
    """

    kind: StudioTranscriptEntryKind
    run_id: str
    text: str
    turn: int
    citations: Union[None, Unset, list["StudioTranscriptEntryCitationsType0Item"]] = UNSET
    created_at: Union[None, Unset, datetime.datetime] = UNSET
    decision: Union[None, Unset, str] = UNSET
    question_kind: Union[None, Unset, str] = UNSET
    seq: Union[None, Unset, int] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        kind = self.kind.value

        run_id = self.run_id

        text = self.text

        turn = self.turn

        citations: Union[None, Unset, list[dict[str, Any]]]
        if isinstance(self.citations, Unset):
            citations = UNSET
        elif isinstance(self.citations, list):
            citations = []
            for citations_type_0_item_data in self.citations:
                citations_type_0_item = citations_type_0_item_data.to_dict()
                citations.append(citations_type_0_item)

        else:
            citations = self.citations

        created_at: Union[None, Unset, str]
        if isinstance(self.created_at, Unset):
            created_at = UNSET
        elif isinstance(self.created_at, datetime.datetime):
            created_at = self.created_at.isoformat()
        else:
            created_at = self.created_at

        decision: Union[None, Unset, str]
        if isinstance(self.decision, Unset):
            decision = UNSET
        else:
            decision = self.decision

        question_kind: Union[None, Unset, str]
        if isinstance(self.question_kind, Unset):
            question_kind = UNSET
        else:
            question_kind = self.question_kind

        seq: Union[None, Unset, int]
        if isinstance(self.seq, Unset):
            seq = UNSET
        else:
            seq = self.seq

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "kind": kind,
                "run_id": run_id,
                "text": text,
                "turn": turn,
            }
        )
        if citations is not UNSET:
            field_dict["citations"] = citations
        if created_at is not UNSET:
            field_dict["created_at"] = created_at
        if decision is not UNSET:
            field_dict["decision"] = decision
        if question_kind is not UNSET:
            field_dict["question_kind"] = question_kind
        if seq is not UNSET:
            field_dict["seq"] = seq

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.studio_transcript_entry_citations_type_0_item import StudioTranscriptEntryCitationsType0Item

        d = dict(src_dict)
        kind = StudioTranscriptEntryKind(d.pop("kind"))

        run_id = d.pop("run_id")

        text = d.pop("text")

        turn = d.pop("turn")

        def _parse_citations(data: object) -> Union[None, Unset, list["StudioTranscriptEntryCitationsType0Item"]]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                citations_type_0 = []
                _citations_type_0 = data
                for citations_type_0_item_data in _citations_type_0:
                    citations_type_0_item = StudioTranscriptEntryCitationsType0Item.from_dict(
                        citations_type_0_item_data
                    )

                    citations_type_0.append(citations_type_0_item)

                return citations_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, list["StudioTranscriptEntryCitationsType0Item"]], data)

        citations = _parse_citations(d.pop("citations", UNSET))

        def _parse_created_at(data: object) -> Union[None, Unset, datetime.datetime]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                created_at_type_0 = isoparse(data)

                return created_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, datetime.datetime], data)

        created_at = _parse_created_at(d.pop("created_at", UNSET))

        def _parse_decision(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        decision = _parse_decision(d.pop("decision", UNSET))

        def _parse_question_kind(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        question_kind = _parse_question_kind(d.pop("question_kind", UNSET))

        def _parse_seq(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        seq = _parse_seq(d.pop("seq", UNSET))

        studio_transcript_entry = cls(
            kind=kind,
            run_id=run_id,
            text=text,
            turn=turn,
            citations=citations,
            created_at=created_at,
            decision=decision,
            question_kind=question_kind,
            seq=seq,
        )

        studio_transcript_entry.additional_properties = d
        return studio_transcript_entry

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
