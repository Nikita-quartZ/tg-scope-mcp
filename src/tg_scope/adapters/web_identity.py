"""Проверка владельца через настройки открытой страницы Telegram Web без чтения сессии."""

from pathlib import Path
from uuid import NAMESPACE_OID, uuid5

from playwright.async_api import Page
from pydantic import Field

from tg_scope.adapters.storage import read_private, write_private
from tg_scope.domain.models import Denied, Model

DIALOGS = "#LeftColumn .chat-list:visible"
MENU = '#LeftColumn [data-testid="main-menu-button"]:visible,#LeftMainHeader button:visible:has(.animated-menu-icon:not(.state-back))'
SETTINGS = '[data-testid="main-menu-settings"]:visible,.MenuItem:visible:has(.icon-settings)'
BACK = '#LeftColumn [data-testid="settings-back"]:visible, #LeftColumn .left-header button:visible:has(.icon-arrow-left)'
SELF = "#LeftColumn .settings-main-scroll .ProfileInfo .Avatar[data-peer-id]:visible"


class Binding(Model):
    profile: str = Field(pattern="^[a-f0-9]{24}$")
    account: str = Field(pattern="^[a-f0-9]{32}$")


async def identify(page: Page, profile: str) -> Binding:
    # В меню настроек Telegram сам показывает профиль текущего пользователя
    start = page.url
    await page.locator(DIALOGS).first.wait_for(state="visible", timeout=8000)
    await page.locator(MENU).click(timeout=4000)
    await page.locator(SETTINGS).click(timeout=3000)
    proof = page.locator(SELF)
    await proof.first.wait_for(state="visible", timeout=4000)
    if await proof.count() != 1:
        raise TimeoutError("ambiguous_profile")
    uid = await proof.get_attribute("data-peer-id", timeout=1500)
    # Telegram ещё может проигрывать анимацию, когда клавиша Escape уже нажата
    back = page.locator(BACK)
    if await back.count() == 1:
        await back.click(timeout=2500)
    else:
        await page.keyboard.press("Escape")
    await proof.wait_for(state="hidden", timeout=3500)
    await page.locator(DIALOGS).first.wait_for(state="visible", timeout=3500)
    if page.url != start:
        raise TimeoutError("navigation_changed")
    if not uid or not uid.isascii() or not uid.isdecimal() or not 0 < int(uid) < 2**53:
        raise TimeoutError("unconfirmed_owner")
    return Binding(profile=profile, account=uuid5(NAMESPACE_OID, f"tg-owner-{profile}-{uid}").hex)


def verify_binding(folder: Path, current: Binding, *, enroll: bool = False) -> None:
    path = folder / "owner.json"
    try:
        saved = Binding.model_validate_json(read_private(path))
    except FileNotFoundError:
        # Только первичный вход. Не связываем старый выбор с неизвестным аккаунтом
        if not enroll or (folder / "selection.json").exists():
            raise Denied from None
        write_private(path, current)
        return
    if current != saved:
        raise Denied
