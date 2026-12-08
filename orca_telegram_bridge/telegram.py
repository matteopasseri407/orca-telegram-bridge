"""The minimum of the Telegram API the bridge needs.

The token sits in the URL: no network error is ever reported with its text, only
with the type or the code, and the original exceptions are not kept attached
(`from None`).
"""
import json
import time
import urllib.error
import urllib.request

MAX_FILE = 20 * 1024 * 1024  # above this Telegram does not let bots download files
MAX_MESSAGE = 4000  # below Telegram's 4096, counted in UTF-16 units


class TelegramError(Exception):
    def __init__(self, reason, code=None, retry_after=None):
        super().__init__(reason)
        self.code = code
        self.retry_after = retry_after


def split(text, limit=MAX_MESSAGE):
    """Cut the text into parts within the limit, preferring line breaks and then spaces."""
    parts = []
    while len(text.encode("utf-16-le")) // 2 > limit:
        units, end = 0, 0
        for character in text:
            units += 2 if ord(character) > 0xFFFF else 1
            if units > limit:
                break
            end += 1
        cut = text.rfind("\n", end // 2, end)
        if cut < 0:
            cut = text.rfind(" ", end // 2, end)
        cut = end if cut < 0 else cut + 1
        parts.append(text[:cut])
        text = text[cut:]
    parts.append(text)
    return [part.rstrip("\n") for part in parts if part.strip()]


class Telegram:
    def __init__(self, token, api, pause=time.sleep):
        self._base = f"{api}/bot{token}"
        self._base_file = f"{api}/file/bot{token}"
        self._pause = pause

    def _call(self, method, data, timeout=30):
        try:
            request = urllib.request.Request(
                f"{self._base}/{method}",
                data=json.dumps(data).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                body = json.load(answer)
        except urllib.error.HTTPError as error:
            try:
                retry = json.load(error).get("parameters", {}).get("retry_after")
            except Exception:
                retry = None
            raise TelegramError(f"{method}: HTTP {error.code}", error.code, retry) from None
        except Exception as error:
            raise TelegramError(f"{method}: {type(error).__name__}") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: rejected", body.get("error_code"))
        return body["result"]

    def updates(self, offset, wait):
        return self._call(
            "getUpdates",
            {"offset": offset, "timeout": wait, "allowed_updates": ["message"]},
            timeout=wait + 15,
        )

    def send(self, chat, text):
        for part in split(text):
            for attempt in range(5):
                try:
                    self._call("sendMessage", {"chat_id": chat, "text": part})
                    break
                except TelegramError as error:
                    transient = error.code is None or error.code == 429 or error.code >= 500
                    if attempt == 4 or not transient:
                        raise
                    self._pause(error.retry_after or 2 ** attempt)

    def typing(self, chat):
        try:
            self._call("sendChatAction", {"chat_id": chat, "action": "typing"}, timeout=10)
        except TelegramError:
            pass  # it is only the "typing" indicator

    def download(self, file_id, destination):
        path = self._call("getFile", {"file_id": file_id}).get("file_path")
        if not path:
            raise TelegramError("getFile: no path")
        partial = destination.with_suffix(".partial")
        try:
            url = f"{self._base_file}/{urllib.request.quote(path)}"
            with urllib.request.urlopen(url, timeout=120) as answer, open(partial, "wb") as output:
                total = 0
                while chunk := answer.read(65536):
                    total += len(chunk)
                    if total > MAX_FILE:
                        raise TelegramError("download: file too large")
                    output.write(chunk)
            partial.replace(destination)
        except TelegramError:
            raise
        except Exception as error:
            raise TelegramError(f"download: {type(error).__name__}") from None
        finally:
            partial.unlink(missing_ok=True)
        return destination
