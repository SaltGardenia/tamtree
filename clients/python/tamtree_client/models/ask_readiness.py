from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.chat_readiness import ChatReadiness
    from ..models.model_choice import ModelChoice
    from ..models.moderation_readiness import ModerationReadiness


T = TypeVar("T", bound="AskReadiness")


@_attrs_define
class AskReadiness:
    """
    Attributes:
        chat (ChatReadiness):
        choices (list['ModelChoice']):
        moderation (ModerationReadiness):
        ready (bool):
    """

    chat: "ChatReadiness"
    choices: list["ModelChoice"]
    moderation: "ModerationReadiness"
    ready: bool
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        chat = self.chat.to_dict()

        choices = []
        for choices_item_data in self.choices:
            choices_item = choices_item_data.to_dict()
            choices.append(choices_item)

        moderation = self.moderation.to_dict()

        ready = self.ready

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "chat": chat,
                "choices": choices,
                "moderation": moderation,
                "ready": ready,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.chat_readiness import ChatReadiness
        from ..models.model_choice import ModelChoice
        from ..models.moderation_readiness import ModerationReadiness

        d = dict(src_dict)
        chat = ChatReadiness.from_dict(d.pop("chat"))

        choices = []
        _choices = d.pop("choices")
        for choices_item_data in _choices:
            choices_item = ModelChoice.from_dict(choices_item_data)

            choices.append(choices_item)

        moderation = ModerationReadiness.from_dict(d.pop("moderation"))

        ready = d.pop("ready")

        ask_readiness = cls(
            chat=chat,
            choices=choices,
            moderation=moderation,
            ready=ready,
        )

        ask_readiness.additional_properties = d
        return ask_readiness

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
