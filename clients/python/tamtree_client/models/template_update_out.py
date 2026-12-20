from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.step_changes import StepChanges


T = TypeVar("T", bound="TemplateUpdateOut")


@_attrs_define
class TemplateUpdateOut:
    """Whether a flow is a managed template copy, and what an update holds.

    Attributes:
        flow_id (str):
        managed (bool):
        status (str):
        auto_update (Union[Unset, bool]):  Default: False.
        available_version (Union[None, Unset, str]):
        edited (Union[Unset, bool]):  Default: False.
        install_id (Union[None, Unset, str]):
        installed_version (Union[None, Unset, str]):
        package (Union[None, Unset, str]):
        theirs (Union['StepChanges', None, Unset]):
        yours (Union['StepChanges', None, Unset]):
    """

    flow_id: str
    managed: bool
    status: str
    auto_update: Union[Unset, bool] = False
    available_version: Union[None, Unset, str] = UNSET
    edited: Union[Unset, bool] = False
    install_id: Union[None, Unset, str] = UNSET
    installed_version: Union[None, Unset, str] = UNSET
    package: Union[None, Unset, str] = UNSET
    theirs: Union["StepChanges", None, Unset] = UNSET
    yours: Union["StepChanges", None, Unset] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.step_changes import StepChanges

        flow_id = self.flow_id

        managed = self.managed

        status = self.status

        auto_update = self.auto_update

        available_version: Union[None, Unset, str]
        if isinstance(self.available_version, Unset):
            available_version = UNSET
        else:
            available_version = self.available_version

        edited = self.edited

        install_id: Union[None, Unset, str]
        if isinstance(self.install_id, Unset):
            install_id = UNSET
        else:
            install_id = self.install_id

        installed_version: Union[None, Unset, str]
        if isinstance(self.installed_version, Unset):
            installed_version = UNSET
        else:
            installed_version = self.installed_version

        package: Union[None, Unset, str]
        if isinstance(self.package, Unset):
            package = UNSET
        else:
            package = self.package

        theirs: Union[None, Unset, dict[str, Any]]
        if isinstance(self.theirs, Unset):
            theirs = UNSET
        elif isinstance(self.theirs, StepChanges):
            theirs = self.theirs.to_dict()
        else:
            theirs = self.theirs

        yours: Union[None, Unset, dict[str, Any]]
        if isinstance(self.yours, Unset):
            yours = UNSET
        elif isinstance(self.yours, StepChanges):
            yours = self.yours.to_dict()
        else:
            yours = self.yours

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "flow_id": flow_id,
                "managed": managed,
                "status": status,
            }
        )
        if auto_update is not UNSET:
            field_dict["auto_update"] = auto_update
        if available_version is not UNSET:
            field_dict["available_version"] = available_version
        if edited is not UNSET:
            field_dict["edited"] = edited
        if install_id is not UNSET:
            field_dict["install_id"] = install_id
        if installed_version is not UNSET:
            field_dict["installed_version"] = installed_version
        if package is not UNSET:
            field_dict["package"] = package
        if theirs is not UNSET:
            field_dict["theirs"] = theirs
        if yours is not UNSET:
            field_dict["yours"] = yours

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.step_changes import StepChanges

        d = dict(src_dict)
        flow_id = d.pop("flow_id")

        managed = d.pop("managed")

        status = d.pop("status")

        auto_update = d.pop("auto_update", UNSET)

        def _parse_available_version(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        available_version = _parse_available_version(d.pop("available_version", UNSET))

        edited = d.pop("edited", UNSET)

        def _parse_install_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        install_id = _parse_install_id(d.pop("install_id", UNSET))

        def _parse_installed_version(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        installed_version = _parse_installed_version(d.pop("installed_version", UNSET))

        def _parse_package(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        package = _parse_package(d.pop("package", UNSET))

        def _parse_theirs(data: object) -> Union["StepChanges", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                theirs_type_0 = StepChanges.from_dict(data)

                return theirs_type_0
            except:  # noqa: E722
                pass
            return cast(Union["StepChanges", None, Unset], data)

        theirs = _parse_theirs(d.pop("theirs", UNSET))

        def _parse_yours(data: object) -> Union["StepChanges", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                yours_type_0 = StepChanges.from_dict(data)

                return yours_type_0
            except:  # noqa: E722
                pass
            return cast(Union["StepChanges", None, Unset], data)

        yours = _parse_yours(d.pop("yours", UNSET))

        template_update_out = cls(
            flow_id=flow_id,
            managed=managed,
            status=status,
            auto_update=auto_update,
            available_version=available_version,
            edited=edited,
            install_id=install_id,
            installed_version=installed_version,
            package=package,
            theirs=theirs,
            yours=yours,
        )

        template_update_out.additional_properties = d
        return template_update_out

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
