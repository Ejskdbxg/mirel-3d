# Универсальный мост страха для Fabric / NeoForge → Mirel-3D

Любой клиентский мод (Fabric или NeoForge) может отправлять сигналы страха на локальный мост Mirel-3D без жёсткой привязки к конкретным хоррор-модам:

**Endpoint:** `POST http://127.0.0.1:8765/fear_event`  
**Content-Type:** `application/json`

## Формат `fear_event`

```json
{
  "source": "fabric",
  "fear_level": 0.86,
  "trigger": "entity_close",
  "detail": "UnknownEntity (3.8 м)",
  "hp": 12
}
```

### Поддерживаемые `trigger`
- `damage` — резкое падение HP / удар
- `entity_spotted` — существо замечено вдалеке (10–18 м)
- `entity_near` — существо рядом (5–10 м)
- `entity_close` — существо вплотную (< 5 м) / погоня
- `darkness` — низкий уровень освещённости (`light <= 4`)
- `anomaly_message` — странное сообщение / шёпот / глитч-текст в чате или actionbar
- `calm` — опасность миновала (сброс в спокойное состояние)

## Минимальный Java-сниппет отправки (Fabric / NeoForge)

```java
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;

public final class MirelFearBridge {
    private static final HttpClient HTTP = HttpClient.newBuilder()
        .connectTimeout(Duration.ofMillis(400))
        .build();
    private static long lastSentMs = 0;

    public static void sendFear(String source, double level, String trigger, String detail, int hp, boolean critical) {
        long now = System.currentTimeMillis();
        if (now - lastSentMs < (critical ? 900 : 1800)) return;
        lastSentMs = now;

        String safeDetail = detail == null ? "" : detail.replace("\"", "'");
        String json = String.format(
            "{\"source\":\"%s\",\"fear_level\":%.2f,\"trigger\":\"%s\",\"detail\":\"%s\",\"hp\":%d}",
            source, Math.max(0.0, Math.min(1.0, level)), trigger, safeDetail, hp
        );
        HttpRequest req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:8765/fear_event"))
            .timeout(Duration.ofMillis(600))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
        HTTP.sendAsync(req, HttpResponse.BodyHandlers.discarding())
            .exceptionally(e -> null); // тихий откат, если Mirel-3D не запущена
    }
}
```

### Где вызывать в моде
- `ClientTickEvents.END_CLIENT_TICK` (Fabric) / `ClientTickEvent.Post` (NeoForge): проверять `player.getHealth()` (дельта HP), `level.getMaxLocalRawBrightness(player.blockPosition())` (темнота), и ближайшие `Entity` в радиусе 18 блоков (враждебные или неизвестные модовые).
- `ClientReceiveMessageEvents.GAME` / `CHAT` (Fabric) или `ClientChatReceivedEvent` (NeoForge): ловить аномальные сообщения / `§k` глитч-текст.
