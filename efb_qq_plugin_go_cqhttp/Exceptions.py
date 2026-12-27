class CoolQClientException(Exception):
    pass


class CoolQAPIFailureException(CoolQClientException):
    pass


class CoolQOfflineException(CoolQClientException):
    pass


class CoolQDisconnectedException(CoolQClientException):
    pass
