// Мирель — Minecraft-бот компаньон (Mineflayer) + телеметрия / сборщик сигналов страха
// Запуск: node bot.js --host localhost --port 25565 --user Mirel [--version auto] [--mode companion_bot] [--bridge http://127.0.0.1:8765]

const mineflayer = require("mineflayer");
const { pathfinder, Movements, goals } = require("mineflayer-pathfinder");
const readline = require("readline");

function arg(name, fallback) {
  const idx = process.argv.indexOf(`--${name}`);
  if (idx !== -1 && process.argv[idx + 1]) return process.argv[idx + 1];
  return fallback;
}

const HOST = arg("host", "localhost");
const PORT = parseInt(arg("port", "25565"), 10);
const USERNAME = arg("user", "Mirel");
const VERSION = arg("version", "auto");
let BOT_MODE = arg("mode", "companion_bot");
const BRIDGE_URL = arg("bridge", "http://127.0.0.1:8765").replace(/\/+$/, "");

console.log(`[Mirel MC] Подключаюсь к ${HOST}:${PORT} как ${USERNAME} (ver=${VERSION}, mode=${BOT_MODE}, мост=${BRIDGE_URL})...`);

const bot = mineflayer.createBot({
  host: HOST,
  port: PORT,
  username: USERNAME,
  version: (VERSION && VERSION !== "auto") ? VERSION : false,
});

bot.loadPlugin(pathfinder);

let followTarget = null;
let guardOrigin = null;
let homePos = null;
let lastNightSentAt = 0;
let lastProactiveChatAt = 0;
const PROACTIVE_LINES = [
  "Слушай, как лучше сделаем — начнём домик строить или сначала дерева побольше нарубим?",
  "Если хочешь, могу помочь с домом или постоять на стрёме, пока ты копаешь!",
  "Какой дом будем строить — уютный деревянный или каменную базу? Скажи, помогу!",
  "Эй, не забывай про еду и факелы! Если что — я рядом, пиши если нужна помощь.",
];

// ─── Универсальный детектор страха + событий (работает с любыми хоррор-модами) ───
let fearLevel = 0.0;
let lastHealth = 20;
let lastFearSendAt = 0;
let lastFearReason = "";
const FEAR_CHAT_RE = /(whisper|footstep|behind you|watching|don't look|run|hide|scream|static|cave|dweller|stalker|шепот|шёпот|шаг[иа]|сзади|смотрит|не оборачивайся|беги|прячься|крик|помехи|темнот|кто-то|оно|рядом)/i;

function isPotentialThreat(entity) {
  if (!entity || !entity.position || entity === bot.entity) return false;
  if (entity.type === "player" || entity.type === "object" || entity.type === "orb" || entity.type === "global") return false;
  const n = String(entity.name || entity.displayName || "").toLowerCase();
  if (/(item|arrow|xp|boat|minecart|armor_stand|painting|falling_block|snowball|egg)/.test(n)) return false;
  return entity.type === "hostile" || entity.type === "mob" || /(dweller|horror|stalker|monster|ghost|shadow|entity|mimic|anomaly|watcher)/.test(n);
}

async function postBridge(path, payload) {
  try {
    await fetch(`${BRIDGE_URL}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(800),
    });
  } catch {
    // При недоступности Mirel-3D продолжаем без сбоев
  }
}

async function sendFearEvent(level, trigger, detail = "", critical = false) {
  const now = Date.now();
  const minCooldown = critical ? 900 : 1800;
  if (now - lastFearSendAt < minCooldown) return;
  if (!critical && level < 0.22 && lastFearReason === "calm") return;

  lastFearSendAt = now;
  lastFearReason = trigger;
  await postBridge("/fear_event", {
    source: "mineflayer",
    fear_level: Number(Math.max(0, Math.min(1, level)).toFixed(2)),
    trigger,
    detail: String(detail || "").slice(0, 120),
    hp: Math.round(bot.health ?? 20),
    timestamp: now,
  });
}

async function sendMcEvent(event, detail = "") {
  await postBridge("/mc_event", {
    event,
    detail: String(detail || "").slice(0, 120),
    hp: Math.round(bot.health ?? 20),
    time_of_day: Math.round(bot.time?.timeOfDay ?? 0),
    connected: true,
  });
}

async function runCompanionCommand(cmd, username = "") {
  if (BOT_MODE === "observer" && ["follow_me", "guard_area", "drop_items"].includes(cmd)) {
    return;
  }
  if (cmd === "follow_me") {
    const pName = username || Object.keys(bot.players).find((n) => n !== bot.username);
    const target = pName ? bot.players[pName]?.entity : null;
    if (!target) {
      bot.chat("Я тебя пока не вижу, подойди поближе!");
      return;
    }
    guardOrigin = null;
    followTarget = pName;
    bot.pathfinder.setGoal(new goals.GoalFollow(target, 2), true);
    bot.chat(`Иду за тобой, ${pName}!`);
  } else if (cmd === "guard_area") {
    followTarget = null;
    guardOrigin = bot.entity?.position?.clone() || null;
    bot.pathfinder.setGoal(null);
    bot.chat("Встала на охрану этой точки!");
  } else if (cmd === "drop_items") {
    const items = bot.inventory?.items() || [];
    for (const it of items.slice(0, 8)) {
      try { await bot.tossStack(it); } catch {}
    }
    bot.chat(items.length ? "Скинула вещи!" : "У меня пустой инвентарь.");
  } else if (cmd === "stop") {
    followTarget = null;
    guardOrigin = null;
    bot.pathfinder.setGoal(null);
  } else if (cmd === "set_home") {
    if (bot.entity?.position) {
      homePos = bot.entity.position.clone();
      bot.chat(`Запомнила наш дом: X=${Math.round(homePos.x)} Y=${Math.round(homePos.y)} Z=${Math.round(homePos.z)}!`);
    }
  } else if (cmd === "go_home") {
    if (!homePos) {
      bot.chat("Я ещё не знаю, где наш дом! Напиши !дом тут рядом с базой.");
      return;
    }
    followTarget = null;
    guardOrigin = null;
    bot.pathfinder.setGoal(new goals.GoalNear(homePos.x, homePos.y, homePos.z, 2), true);
    bot.chat("Бегу домой на базу!");
  } else if (cmd === "deposit_chest") {
    const chestBlk = bot.findBlock({ matching: (b) => b.name && (b.name === "chest" || b.name === "trapped_chest"), maxDistance: 16 });
    if (!chestBlk) {
      bot.chat("Рядом (в радиусе 16 блоков) не вижу сундука!");
      return;
    }
    const items = (bot.inventory?.items() || []).filter((it) => !/(sword|pickaxe|axe|shovel|bread|apple|cooked)/i.test(it.name));
    if (!items.length) {
      bot.chat("У меня нет лишних ресурсов для сундука.");
      return;
    }
    try {
      await bot.pathfinder.goto(new goals.GoalNear(chestBlk.position.x, chestBlk.position.y, chestBlk.position.z, 2));
      const chest = await bot.openContainer(chestBlk);
      let count = 0;
      for (const it of items.slice(0, 10)) {
        try { await chest.deposit(it.type, null, it.count); count += it.count; } catch {}
      }
      chest.close();
      bot.chat(`Сложила в сундук ${count} шт. ресурсов!`);
    } catch {
      bot.chat("Не смогла открыть сундук — проверь, не заперт ли он сверху.");
    }
  } else if (cmd === "build_house") {
    const blocks = (bot.inventory?.items() || []).filter((it) => /(planks|log|cobblestone|stone|dirt|brick)/i.test(it.name));
    if (!blocks.length) {
      bot.chat("У меня пока нет блоков для дома! Дай мне досок/булыжника или напиши !дерево, я добуду.");
      return;
    }
    const p = bot.entity?.position;
    if (!p) return;
    bot.chat("Начинаю помогать с основанием домика! Как лучше — побольше сделать или уютный 5x5?");
    let placed = 0;
    const offsets = [[2, 0, 0], [3, 0, 0], [2, 0, 1], [2, 0, 2], [3, 0, 2]];
    for (const [dx, dy, dz] of offsets) {
      const blkItem = (bot.inventory?.items() || []).find((it) => /(planks|log|cobblestone|stone|dirt|brick)/i.test(it.name));
      if (!blkItem) break;
      try {
        await bot.equip(blkItem, "hand");
        const ref = bot.blockAt(p.offset(dx, dy - 1, dz));
        if (ref && ref.name !== "air") {
          const targetBlk = bot.blockAt(p.offset(dx, dy, dz));
          if (targetBlk && targetBlk.name === "air") {
            await bot.placeBlock(ref, { x: 0, y: 1, z: 0 });
            placed++;
          }
        }
      } catch {}
    }
    bot.chat(placed > 0 ? `Поставила ${placed} блоков для начала! Продолжить стены?` : "Подойди на ровную полянку и скажи ещё раз — поставлю блоки!");
  } else if (cmd === "gather_wood") {
    const logBlock = bot.findBlock({ matching: (b) => b.name && b.name.includes("_log"), maxDistance: 24 });
    if (!logBlock) {
      bot.chat("Поблизости не вижу деревьев, пойдём поищем вместе?");
      return;
    }
    bot.chat("Вижу дерево, бегу добывать брёвна!");
    try {
      await bot.pathfinder.goto(new goals.GoalGetToBlock(logBlock.position.x, logBlock.position.y, logBlock.position.z));
      await bot.dig(logBlock);
      bot.chat("Добыла бревно! Ещё нарубить или строим дом?");
    } catch {
      bot.chat("Ой, не смогла дотянуться до дерева — покажи другое!");
    }
  } else if (cmd === "status") {
    const p = bot.entity?.position;
    const coords = p ? `X=${Math.round(p.x)} Y=${Math.round(p.y)} Z=${Math.round(p.z)}` : "?";
    bot.chat(`HP=${Math.round(bot.health ?? 20)}, координаты: ${coords}`);
    sendMcEvent("status", coords);
  }
}

// Команды от Python-моста (через голос/текст Мирель)
const rl = readline.createInterface({ input: process.stdin, terminal: false });
rl.on("line", (line) => {
  try {
    const msg = JSON.parse(line);
    if (msg.cmd === "set_mode" && (msg.mode === "observer" || msg.mode === "companion_bot")) {
      BOT_MODE = msg.mode;
    } else if (msg.cmd === "say" && msg.text) {
      const clean = String(msg.text).replace(/\s+/g, " ").trim().slice(0, 220);
      if (clean) bot.chat(clean);
    } else if (msg.cmd) {
      runCompanionCommand(msg.cmd, msg.arg || "");
    }
  } catch {}
});

bot.once("spawn", () => {
  const mcData = require("minecraft-data")(bot.version);
  const defaultMove = new Movements(bot, mcData);
  bot.pathfinder.setMovements(defaultMove);
  lastHealth = bot.health ?? 20;
  console.log("[Mirel MC] Я зашла в игру!");
  sendMcEvent("status", `spawned on ${HOST}:${PORT}`);
  bot.chat("Привет! Я Мирель. Команды: !ко мне, !стой, !охраняй, !скинь, !статус");
});

bot.on("death", () => {
  sendMcEvent("death", "Мирель погибла");
});

bot.on("health", () => {
  const hp = bot.health ?? 20;
  const drop = lastHealth - hp;
  if (hp <= 6 && lastHealth > 6) {
    sendMcEvent("low_hp", `HP=${Math.round(hp)}`);
  }
  if (drop >= 2) {
    const spike = Math.min(0.65, drop * 0.14);
    fearLevel = Math.min(1.0, fearLevel + spike);
    sendFearEvent(fearLevel, "damage", `HP -${Math.round(drop)} (осталось ${Math.round(hp)})`, drop >= 4 || hp <= 8);
  }
  lastHealth = hp;
});

bot.on("messagestr", (message) => {
  const txt = String(message || "").trim();
  if (!txt || txt.startsWith(`<${bot.username}>`)) return;
  const hasGlitch = /[§\u0300-\u036f\u2580-\u259f]{2,}/.test(txt);
  if (hasGlitch || FEAR_CHAT_RE.test(txt)) {
    fearLevel = Math.min(1.0, fearLevel + 0.35);
    sendFearEvent(fearLevel, "anomaly_message", txt.slice(0, 80), fearLevel >= 0.72);
  }
});

bot.on("chat", async (username, message) => {
  if (username === bot.username) return;
  const msg = message.trim().toLowerCase();

  if (msg === "!ко мне" || msg === "!за мной" || msg === "!follow") {
    await runCompanionCommand("follow_me", username);
  } else if (msg === "!охраняй" || msg === "!guard") {
    await runCompanionCommand("guard_area", username);
  } else if (msg === "!скинь" || msg === "!дроп" || msg === "!drop") {
    await runCompanionCommand("drop_items", username);
  } else if (msg === "!статус" || msg === "!status") {
    await runCompanionCommand("status", username);
  } else if (msg === "!построй дом" || msg === "!дом" || msg === "!строй") {
    await runCompanionCommand("build_house", username);
  } else if (msg === "!дом тут" || msg === "!sethome") {
    await runCompanionCommand("set_home", username);
  } else if (msg === "!домой" || msg === "!home") {
    await runCompanionCommand("go_home", username);
  } else if (msg === "!в сундук" || msg === "!сундук" || msg === "!chest") {
    await runCompanionCommand("deposit_chest", username);
  } else if (msg === "!стой" || msg === "!stop") {
    await runCompanionCommand("stop", username);
    bot.chat("Остановилась, жду.");
  } else if (msg === "!прыжок" || msg === "!jump") {
    if (BOT_MODE !== "observer") {
      bot.setControlState("jump", true);
      setTimeout(() => bot.setControlState("jump", false), 450);
    }
  } else if (msg === "!координаты" || msg === "!pos") {
    const p = bot.entity.position;
    bot.chat(`Я тут: X=${Math.round(p.x)} Y=${Math.round(p.y)} Z=${Math.round(p.z)}`);
  } else if ((msg === "!дерево" || msg === "!wood") && BOT_MODE !== "observer") {
    await runCompanionCommand("gather_wood", username);
  } else if (!msg.startsWith("!")) {
    // Живой диалог в чате Minecraft: пересылаем сообщение игрока в Mirel-3D для ответа
    await postBridge("/mc_event", {
      event: "player_chat",
      detail: `${username}: ${message.trim().slice(0, 180)}`,
      hp: Math.round(bot.health ?? 20),
      time_of_day: Math.round(bot.time?.timeOfDay ?? 0),
      connected: true,
    });
  }
});

bot.on("physicsTick", () => {
  if (followTarget && bot.players[followTarget]?.entity) {
    const headPos = bot.players[followTarget].entity.position.offset(0, 1.6, 0);
    bot.lookAt(headPos);
  } else if (guardOrigin && bot.entity?.position) {
    if (bot.entity.position.distanceTo(guardOrigin) > 3.5) {
      bot.pathfinder.setGoal(new goals.GoalNear(guardOrigin.x, guardOrigin.y, guardOrigin.z, 1));
    }
  }
});

// Сбор темноты, приближения существ, криперов и ночи (раз в 500 мс)
setInterval(() => {
  if (!bot.entity || !bot.entity.position) return;

  const tod = Number(bot.time?.timeOfDay ?? 0);
  if (tod >= 13000 && tod <= 23000 && Date.now() - lastNightSentAt > 45000) {
    lastNightSentAt = Date.now();
    sendMcEvent("night", `time=${tod}`);
  }

  let nearestThreat = null;
  let nearestDist = 999;
  for (const ent of Object.values(bot.entities)) {
    if (!isPotentialThreat(ent)) continue;
    const d = bot.entity.position.distanceTo(ent.position);
    if (d < nearestDist) {
      nearestDist = d;
      nearestThreat = ent;
    }
    const ename = String(ent.name || ent.displayName || "").toLowerCase();
    if (ename.includes("creeper") && d < 7.0) {
      sendMcEvent("creeper_near", `Creeper (${d.toFixed(1)} м)`);
    }
  }

  let light = 15;
  try {
    const blk = bot.blockAt(bot.entity.position);
    if (blk && typeof blk.light === "number") light = blk.light;
  } catch {}

  let targetBoost = 0;
  let trigger = "";
  let detail = "";
  let critical = false;

  if (nearestThreat && nearestDist < 18) {
    if (nearestDist < 5) {
      targetBoost = 0.92;
      trigger = "entity_close";
      critical = true;
    } else if (nearestDist < 10) {
      targetBoost = 0.65;
      trigger = "entity_near";
    } else {
      targetBoost = 0.38;
      trigger = "entity_spotted";
    }
    detail = `${nearestThreat.displayName || nearestThreat.name || "существо"} (${nearestDist.toFixed(1)} м)`;
  } else if (light <= 4) {
    targetBoost = 0.42;
    trigger = "darkness";
    detail = `свет=${light}`;
  }

  if (targetBoost > fearLevel) {
    fearLevel = Math.min(1.0, fearLevel + (targetBoost - fearLevel) * 0.55);
  } else {
    fearLevel = Math.max(0.0, fearLevel - 0.08);
  }

  if (trigger && fearLevel >= 0.25) {
    sendFearEvent(fearLevel, trigger, detail, critical);
  } else if (fearLevel < 0.15 && lastFearReason !== "calm") {
    sendFearEvent(0.0, "calm", "", false);
  }

  // Живой напарник: раз в ~75с в спокойной обстановке спрашивает как лучше / предлагает помощь с домом
  if (BOT_MODE === "companion_bot" && fearLevel < 0.18 && Date.now() - lastProactiveChatAt > 75000) {
    const hasOtherPlayer = Object.keys(bot.players).some((n) => n !== bot.username && bot.players[n]?.entity);
    if (hasOtherPlayer) {
      lastProactiveChatAt = Date.now();
      const line = PROACTIVE_LINES[Math.floor(Math.random() * PROACTIVE_LINES.length)];
      bot.chat(line);
    }
  }
}, 500);

bot.on("kicked", (reason) => console.log("[Mirel MC] Кикнули:", reason));
bot.on("error", (err) => console.log("[Mirel MC] Ошибка:", err.message));
bot.on("end", () => console.log("[Mirel MC] Отключилась от сервера."));

