"""Защитный фильтр перед выдачей текста клиенту MCP, включая поиск и просмотр выдачи."""

import re
from unicodedata import category, normalize

HIDDEN = "Сообщение скрыто из-за возможных данных для входа"
# Закрываем сообщение целиком. Значение может быть в следующей строке, а ключ в конце
_MARKERS = re.compile(
    r"""
    \b(?:password|passwd|passphrase|парол[ьяеию]|паролем|парольный|одноразов\w*\s+код|otp|totp|
    код\s+(?:(?:для|от|из|на)\s+)?(?:входа|вход|подтверждения|доступа|авторизации|telegram|телеграм\w*)|
    login\s+code|verification\s+code|security\s+code|one[ -]time\s+(?:code|password))\b
    |(?:^|[^\w]|_)(?:(?:api|private|secret|access|auth|bot|refresh|client|session|signing|ssh)
       [\s_-]?(?:key|token|hash|secret|cookie|id)|authorization|cookie|token|токен|secret|pass|pwd|
       password|passwd|пароль|код|pin|пин|ключ(?:\s+api)?)[\"'\x60\s]*[:=]\s*\S
    |\b(?:api[ _-]?key|api[ _-]?hash|access[ _-]?token|bot[ _-]?token|
    private[ _-]?key|токен|токены|секретный\s+ключ|bearer|basic)\s+\S{4,}
    |\b(?:sk-(?:proj-|ant-)?|gh[pousr]_|github_pat_|xox[bpars]-|AIza|AKIA|ASIA|
    glpat-|sk_live_|rk_live_|sk_test_)[\w-]{12,}
    |\b\d{6,14}:[a-z0-9_-]{25,}
    |\beyJ[\w-]{5,}\.[\w-]{8,}\.[\w-]{6,}
    |-----BEGIN\s+(?:[A-Z0-9 ]{1,40}\s+)?PRIVATE\s+KEY-----
    |(?:[a-z][a-z0-9+.-]{1,20}://)[^\s/@:]+:[^\s/@]+@
    |(?:tg://login|otpauth://|[?&](?:sig|signature|x-amz-signature|auth|key|code|token|secret|access_token)=)
    |^\s*\d(?:[\s-]?\d){3,7}\s*$
    |\b(?:код|pin|пин|code)\s*[-:–=]?\s*\d{4,8}\b
    |\b[0-9a-f]{32,64}\b
    """,
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)


def sensitive(value: str) -> bool:
    # Проверяем весь исходный текст, до усечения и без невидимых разделителей
    normalized = normalize("NFKC", value)
    visible = "".join(c for c in normalized if c.isspace() or category(c) not in {"Cf", "Cc", "Cs"})
    return bool(_MARKERS.search(visible))


def safe_label(value: str, size: int) -> str:
    if sensitive(value):
        return "Скрыто"
    return "".join(c for c in value[:size] if category(c) not in {"Cf", "Cc", "Cs"})
