"""Exceptions raised by pyanova-ble."""


class AnovaBLEError(Exception):
    """The cooker could not be reached or gave an unexpected reply."""


class AnovaBLERejectedError(AnovaBLEError):
    """The cooker kept its old value, e.g. because the new one is out of range."""


class AnovaBLENotRunningError(AnovaBLEError):
    """The command only works while the cooker is cooking."""
