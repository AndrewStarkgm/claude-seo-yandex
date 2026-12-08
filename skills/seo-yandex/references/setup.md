# Настройка доступа к API Яндекса

Один OAuth-токен работает для Вебмастера и Метрики. Вордстат теперь часть Yandex Cloud Search API:
нужны API-ключ сервисного аккаунта и идентификатор каталога.

## 1. Приложение и токен

1. Создайте приложение: https://oauth.yandex.ru/client/new
   - Платформа: «Веб-сервисы», Redirect URI: `https://oauth.yandex.ru/verification_code`
   - Права: **Яндекс.Вебмастер** (`webmaster:verify` - обязательно: без него Вебмастер отдаёт список сайтов, но не данные, scope COMMON; `webmaster:hostinfo` - внешние ссылки), **Яндекс.Метрика**
     (`metrika:read`). Для Вордстата - доступ запрашивается отдельно (см. п. 3).
2. Получите токен (откройте в браузере, войдя в аккаунт, где подтверждены сайты):
   `https://oauth.yandex.ru/authorize?response_type=token&client_id=<ClientID>`
3. Вордстат (Yandex Cloud Search API, раздел Wordstat):
   - в консоли Yandex Cloud выберите каталог и скопируйте его ID (`wordstat_folder_id`);
   - создайте сервисный аккаунт с ролью `search-api.webSearch.user`;
   - выпустите для него API-ключ с областью действия `yc.search-api.execute` (`wordstat_api_key`).
   Вместо ключа можно передать IAM-токен (`wordstat_iam_token`), но он живёт 12 часов.
   Использование Search API может тарифицироваться по каталогу: проверьте тарифы в консоли.

   Старый Wordstat API с OAuth-токеном (`api.wordstat.yandex.net`) на декабрь 2026 недоступен: хост отдаёт
   сертификат сайта wordstat, проверка показывает `endpoint_moved`. `wordstat_token` оставлен как запасной
   вариант на случай, если Яндекс вернёт его.

Токен живёт год. Аккаунт должен иметь доступ к сайтам в Вебмастере и к счётчику Метрики.

## 2. Конфиг

`~/.config/claude-seo/yandex-api.json` (права 600):
```json
{
  "oauth_token": "y0_...",
  "wordstat_api_key": "AQVN...",
  "wordstat_folder_id": "b1g...",
  "metrika_counter_id": 12345678,
  "default_host": "https://example.ru",
  "token_expires": "2027-11-30"
}
```
`token_expires` (необязательно) - дата, когда токен перестанет работать (дата выдачи + год).
Проверка перед аудитом предупредит за 14 дней.
Или переменные окружения: `YANDEX_OAUTH_TOKEN`, `YANDEX_CLOUD_API_KEY`, `YANDEX_CLOUD_FOLDER_ID`,
`YANDEX_CLOUD_IAM_TOKEN` (или `YANDEX_AI_STUDIO_API_KEY` / `_FOLDER_ID` / `_IAM_TOKEN`),
`YANDEX_WORDSTAT_TOKEN` (старый API), `YANDEX_METRIKA_COUNTER`,
`YANDEX_DEFAULT_HOST`.

## 3. Проверка

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/claude-seo" run yandex_auth.py --check
```
Ожидается `webmaster ok`, `metrika ok`. Для Cloud-Вордстата `--check` пишет `not_probed`, чтобы не тратить
запрос; реальная проверка: `--preflight --probe-wordstat` (один запрос к API). Какой бэкенд выбран:
`yandex_wordstat.py backend`.

Перед каждым аудитом (делается автоматически шагом 0 `/seo yandex audit`):
```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/claude-seo" run yandex_auth.py --preflight --host https://example.ru
```
Код 0 - Вебмастер доступен; 2 - токен истёк или отозван (`token_invalid`), нет прав (`no_access`), у токена нет права `webmaster:verify` (`scope_missing`),
сайта нет в этом аккаунте (`host_not_found`) или права не подтверждены (`host_unverified`); 1 - токена нет.

Никогда не вставляйте токен в чат, отчёты, URL или коммиты.
