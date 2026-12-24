/**
 * Переходник к Telegram Bot API на Cloudflare Workers.
 *
 * Зачем: с российского сервера api.telegram.org периодически недоступен —
 * соединение висит по 13+ секунд или обрывается, и бот в это время
 * молчит: не получает /start и не может ответить. Переходник принимает
 * запросы бота и передаёт их в Telegram со своего адреса.
 *
 * ОДНОГО ВОРКЕРА ХВАТИТ НА ВСЕ БОТЫ. Какой это бот, видно из самого
 * запроса, так что заводить переходник на каждого не нужно.
 *
 * Токен бота здесь не хранится: он приходит в адресе запроса
 * (/bot<токен>/метод) и передаётся дальше как есть. Без токена
 * переходник бесполезен, поэтому открытый адрес не опасен.
 * BOT_IDS — необязательная переменная воркера: список своих ботов
 * через запятую. Задан — переходник обслуживает только их и не годится
 * чужим как бесплатный прокси. Новый бот — допишите его номер.
 *
 * КАК ПОСТАВИТЬ (пять минут, бесплатно)
 *
 *  1. dash.cloudflare.com → Workers & Pages → Create → Start with Hello
 *     World → Deploy.
 *  2. Edit code → вставить этот файл целиком вместо образца → Deploy.
 *  3. Settings → Variables → BOT_IDS = номера своих ботов через запятую
 *     (число из токена до двоеточия). Необязательно, но лучше задать.
 *  4. Скопировать адрес вида https://<имя>.<аккаунт>.workers.dev
 *  5. Передать адрес установщику: ops/server.sh install --relay https://<адрес>
 *     Если бот уже установлен: панель → «Подключения» → «Связь с Telegram».
 *
 * Бесплатного тарифа хватает: 100 000 запросов в сутки, а бот на long
 * polling делает запрос раз в несколько секунд плюс по одному на ответ.
 */

const UPSTREAM = 'api.telegram.org'

// Вход в панель через Telegram идёт по другому адресу — oauth.telegram.org,
// и его режут так же. Сервер обращается туда дважды: меняет код на токен
// и берёт ключи для проверки подписи. Эти два запроса проходят здесь
// под префиксом /oauth/. Страницу входа открывает браузер человека,
// она через переходник не идёт и ему не нужна.
const OAUTH_UPSTREAM = 'oauth.telegram.org'
const OAUTH_PREFIX = '/oauth/'

export default {
  async fetch(request, env) {
    const url = new URL(request.url)

    if (url.pathname.startsWith(OAUTH_PREFIX)) {
      const target = new URL(url)
      target.hostname = OAUTH_UPSTREAM
      target.protocol = 'https:'
      target.port = ''
      target.pathname = url.pathname.slice(OAUTH_PREFIX.length - 1)

      const forwarded = new Request(target, request)
      forwarded.headers.set('Host', OAUTH_UPSTREAM)
      const answer = await fetch(forwarded)
      const headers = new Headers(answer.headers)
      headers.delete('content-encoding')
      return new Response(answer.body, { status: answer.status, headers })
    }

    // Только Bot API и файлы ботов: /bot<id>:<секрет>/… и /file/bot<id>:<секрет>/…
    const match = url.pathname.match(/^\/(?:file\/)?bot(\d+):[\w-]+\//)
    if (!match) {
      return new Response('ok', { status: 200 })
    }
    const allowed = String(env.BOT_IDS || env.BOT_ID || '')
      .split(',')
      .map((id) => id.trim())
      .filter(Boolean)
    if (allowed.length && !allowed.includes(match[1])) {
      return new Response('Forbidden', { status: 403 })
    }

    url.hostname = UPSTREAM
    url.protocol = 'https:'
    url.port = ''

    // Тело потоком: файлы и видео весят мегабайты
    const forwarded = new Request(url, request)
    forwarded.headers.set('Host', UPSTREAM)

    const answer = await fetch(forwarded)
    const headers = new Headers(answer.headers)
    headers.delete('content-encoding')
    return new Response(answer.body, { status: answer.status, headers })
  },
}
