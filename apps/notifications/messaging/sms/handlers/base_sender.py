"""What every SMS provider must offer."""


class BaseSMSSender:
    name = "base"

    def send_sms(self, *, to: str, text: str) -> str:
        raise NotImplementedError

    async def send_sms_async(self, *, to: str, text: str) -> str:
        raise NotImplementedError
