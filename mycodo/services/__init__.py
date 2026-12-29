"""What Mycodo does with its settings, in one place: the pages, the API and the daemon all call these."""

from mycodo.services.devices import (
    ChannelInfo,
    DeviceInfo,
    DeviceService,
    GroupInfo,
    Incomplete,
    InterlockInfo,
    InUse,
    MeasurementInfo,
    NotAllowed,
    NotFound,
    ServiceError,
    Use,
)
from mycodo.services.methods import InvalidMethod, LaidInfo, MethodInfo, MethodService, RowInfo
from mycodo.services.places import Places, Standing
from mycodo.services.settings import SettingsService
from mycodo.services.users import (
    ApiKeyInfo,
    LoginInfo,
    RoleInfo,
    TooBusy,
    TooManyTries,
    UserInfo,
    UserService,
    WrongLogin,
)

__all__ = [
    "ApiKeyInfo",
    "LoginInfo",
    "RoleInfo",
    "TooBusy",
    "TooManyTries",
    "UserInfo",
    "UserService",
    "WrongLogin",
    "ChannelInfo",
    "DeviceInfo",
    "DeviceService",
    "GroupInfo",
    "InUse",
    "InvalidMethod",
    "LaidInfo",
    "MethodInfo",
    "MethodService",
    "RowInfo",
    "Incomplete",
    "InterlockInfo",
    "MeasurementInfo",
    "NotAllowed",
    "NotFound",
    "Places",
    "Standing",
    "ServiceError",
    "SettingsService",
    "Use",
]
