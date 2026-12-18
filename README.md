# Descent of the Three

A Diablo-style dungeon crawler that runs in the browser. No build step, no dependencies, no framework. Plain HTML, CSS and JavaScript drawn on a canvas.

Heroes: **Sean** (sorcerer-warlock), **Mikey** (barbarian-warrior), **Mark** (necromancer-druid).

## Host it on GitHub Pages

1. Create a new repository on GitHub (public, for the free plan).
2. Upload everything in this folder to the repository root, so `index.html` sits at the top level.
   - Web: **Add file > Upload files**, drag the whole folder contents in, commit.
   - Or from a terminal:
     ```
     git init
     git add .
     git commit -m "First version"
     git branch -M main
     git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
     git push -u origin main
     ```
3. In the repository go to **Settings > Pages**. Under **Build and deployment** choose **Deploy from a branch**, pick `main` and folder `/ (root)`, then Save.
4. After a minute the game is live at `https://YOUR-NAME.github.io/YOUR-REPO/`. Every push to `main` updates it.

## Run it locally

Double-clicking `index.html` works. If your browser is fussy about local files, run a tiny server in this folder:

```
python3 -m http.server 8000
```

Then open http://localhost:8000.

## Controls

| | Desktop | Phone |
|---|---|---|
| Move | WASD, arrow keys, or click the floor | Drag with left thumb |
| Attack | Click a monster, or hold Space | Attack button |
| Skills | 1 to 4, or right-click for skill 1 | Skill buttons |
| Potions | Q (health), E (resource) | Potion buttons |
| Gear panel | C | C button |
| Pause | Esc | II button |

## Project map

Everything is loaded as plain scripts that share one global scope. The load order is set at the bottom of `index.html`.

```
index.html        Page shell, title screen markup, script order
css/style.css     Title, hero select and death screen styling, colour variables
js/util.js        Canvas sizing, random helpers, sound effects
js/data.js        Heroes, skills (names, costs, cooldowns), enemy stats, rarities, affixes, names
js/items.js       Random loot generator and the score used for auto-equip
js/world.js       Dungeon generation, pathfinding, line of sight, enemy spawning
js/camp.js        Feckard's camp, dungeon gates, shop, travel between areas
js/hero.js        Player creation, stat formulas, levelling, pickups, potions
js/combat.js      Effects, damage, loot drops, death
js/skills.js      What each skill does, casting, basic attacks
js/update.js      Per-frame logic: movement, enemy AI, boss, minions, projectiles
js/input.js       Keyboard, mouse and touch handling
js/sprites.js     Hero art and the shared drawing helpers
js/monsters.js    Monster, minion and Feckard art
js/bosses.js      Unique art, wake-up lines and signature attacks for all ten bosses
js/render.js      Floor and wall tiles, torches, lighting, effects, the main draw call
js/hud.js         Orbs, skill bar, minimap, gear panel, skill icons
js/config.js      Online leaderboard address (LB_URL)
js/debug.js       Hidden test menu
js/arena.js       Endless Arena (bonus mode after beating the game) and the shared boss spawner
js/ending.js      Victory scroll, 3-letter name entry, Hall of Heroes leaderboard
js/main.js        Title screen, respawn, main loop (loads last)
```

## Customizing

### Story and text

| To change | Edit |
|---|---|
| Hero names, titles, descriptions | `CL` in `js/data.js` (`name`, `role`, `desc`) |
| Skill names and tooltips | `skills` inside each hero in `js/data.js` |
| Floor names | `LVLN` in `js/data.js` |
| Boss names | `BOSSN` in `js/data.js` |
| Enemy names | `ET` in `js/data.js` (`n`) |
| Item names | `UNI` (unique items), `RA` and `RB` (rare names), `BASES`, and `AFF` prefixes and suffixes in `js/data.js` |
| Title screen and help text | `index.html` |
| Opening hint | `newHero()` in `js/hero.js` |
| Death message | `die()` in `js/combat.js` |
| Floor banner ("Boss Floor 3") | `genLevel()` in `js/world.js` |
| Boss shout | search `calls his servants` in `js/update.js` |

There is no cutscene or dialogue system yet. The simplest way to add story is to call `msg('text', '#colour')` when something happens, for example on arriving at a floor in `genLevel()`, or when the boss dies in `kill()`. For longer text, add a banner or a DOM overlay like the death screen.

### Mechanics and balance

| To change | Edit |
|---|---|
| Hero health, resource, damage, speed, armor, attack range and speed | `CL` in `js/data.js` (`hp`, `hpL` is per level, and so on) |
| Enemy health, damage, speed, XP, aggro range | `ET` in `js/data.js` |
| How enemies scale with depth | `spawn()` in `js/world.js` (`hm`, `dm`) |
| Which enemies appear on which floor | the `pool` in `genLevel()` in `js/world.js` |
| Boss every N floors | `depth%3===0` in `genLevel()` in `js/world.js` |
| Floor size and room count | `MW`, `MH` and `want` in `js/world.js` |
| XP needed per level | `xpFor` in `js/hero.js` |
| Level at which skills unlock | `lv` on each skill in `js/data.js` |
| Armor and crit formulas | `hurtPlayer()` in `js/combat.js`, `armorNow` and `critNow` in `js/hero.js` |
| Potion strength and price | `drink()` in `js/hero.js` |
| Drop rates | `kill()` in `js/combat.js` (boss drops) and `genItem()` in `js/items.js` (rare and unique odds scale by dungeon: `ra` and `uq`) |
| Potion carry limit | `POTMAX` in `js/data.js` |
| Rarity odds | `genItem()` in `js/items.js`; stat multipliers in `RAR` in `js/data.js` |
| Item stat ranges | `AFF` in `js/data.js` |
| Boss moves | the `if(e.boss)` block in `updEnemy()` in `js/update.js` |

### Adding a skill

1. Add an entry to the hero's `skills` list in `js/data.js` (`n`, `ic`, `lv`, `mana`, `cd`, `d`). The game uses four slots.
2. Replace the matching function in `FN` in `js/skills.js`. It receives the aim angle and the aim point. Return `false` to cancel the cast without spending resources.
3. Give it an icon: set `ic` to an existing name or add one to `ICONS` in `js/hud.js`.

Helpers you can use inside a skill: `shoot()` for projectiles, `strike()` for area damage, `arcStrike()` for melee swings, `hurt()`, `bolt()`, `ring()`, `burst()`.

### Adding an enemy

1. Add stats to `ET` in `js/data.js`. Use `melee:1` or `ranged:1` with `range`, `keep`, `psp` and `pcol`.
2. Add it to the `pool` in `genLevel()` in `js/world.js`.
3. Add a drawing entry with the same key to `ENM` in `js/monsters.js`.

### Adding a hero

Add an entry to `CL` in `js/data.js`, a skill list in `FN` in `js/skills.js`, a drawing branch in `drawHero()` in `js/sprites.js`, and any special behavior (Mikey's Fury is in `hurt()` and `updPlayer()`). The title screen builds its cards from `CL`, so the card appears on its own.

### Graphics

- **Characters and monsters:** heroes in `HERO` in `js/sprites.js`, monsters in `ENM` in `js/monsters.js`. Everything is drawn from canvas shapes with gradients, glow and shading. To use real art, replace an entry's body with `g.drawImage(...)` calls using sprite sheets.
- **Dungeon look:** `drawTiles()` in `js/render.js` holds the floor and wall colours and wall bricks. Torches are drawn at the bottom of the same function.
- **Lighting:** the darkness layer in `draw()` in `js/render.js`. Change `rgba(4,2,3,.94)` for darkness strength and the `light(...)` radii for how far you see.
- **Interface:** layout lives in `drawHUD()` in `js/hud.js`. Skill icons are in `ICONS`.
- **Title and death screens, colours, fonts:** `css/style.css` and the font link in `index.html`.
- **Sound:** `sfx()` in `js/util.js` makes simple tones. Swap in audio files if you prefer.

### Camp, dungeons and bosses

- **Camp and shop:** `js/camp.js`. Feckard Dain's art is in `drawCamp()`, his shop stock in `stockShop()` (prices and item level), potion prices in `potPrice()`, and his lines in `LORE`.
- **Dungeons:** the `DUN` list in `js/data.js` holds all five. Each has a name, colours for floor, walls, torches and darkness, an enemy `pool` (plus a tougher `pool2` from level 2), boss names and boss colours. Add a sixth entry and a gate, and update the `5`s in `camp.js` and `update.js`.
- **Levels and bosses:** every dungeon has 4 levels (`LV` in `js/data.js`). Level 2 has a hard boss and level 4 a much harder one (`genLevel()` in `js/world.js`: more life, damage and speed, plus a bigger attack ring and more minions in `js/update.js`). Difficulty rises across all 25 levels (`depth` in `enter()` in `js/camp.js`).
- **Boss attacks:** each boss has two signature moves in `BOSSMV` in `js/bosses.js` (poison pools, undertow, sandstorm, magma quake, hellfire rain, blizzard, starfall and so on). They are built from `hazard()` (ground zones with a warning circle), `fan()` and `bring()` (projectile fans and rings). Bosses have 2x health: change `boss.hpMax*=2` in `genLevel()` in `js/world.js`.
- **Unlocking:** beating a level 4 boss unseals the next gate (`P.unlocked`). This lasts for the session only.

### Ending and leaderboard

- **Ending text:** the `#rollin` block in `index.html` (scroll speed is `34s` in `css/style.css`). It plays when the last stairs of the fifth dungeon are used (`victory()` in `js/ending.js`).
- **Leaderboard:** scores are stored in the browser under `dot-lb` (name, hero, play time, gold collected, kills, level, date). Columns are listed in `COLS` in `js/ending.js`; add a field to the saved entry and a column to extend it. It is per browser, not shared between players.
- **Minimap portals:** the blue square is the camp portal, the purple one the way down (red while a boss still guards it). They appear once you have explored their spot (`drawMini()` in `js/hud.js`).
- **Resuming levels:** leaving a dungeon through the camp portal stores that level (`stash()` in `js/camp.js`) and the gate returns you to it.

### Online leaderboard (shared by everyone)

GitHub Pages cannot store data, so the shared leaderboard uses a free Firebase Realtime Database. One-time setup, about 5 minutes:

1. Go to https://console.firebase.google.com and sign in with a Google account. Click **Create a project**, name it (for example `descent-of-the-three`), and turn Google Analytics off.
2. In the left menu choose **Build > Realtime Database**, click **Create Database**, pick any location, and start in **locked mode**.
3. Open the **Rules** tab, delete what is there, paste in the whole contents of `firebase-rules.json` from this project, and click **Publish**. These rules let anyone read scores and add a new score, but never edit or delete one, and reject anything that is not a valid score.
4. Open the **Data** tab. At the top is your database address, like `https://descent-of-the-three-default-rtdb.firebaseio.com`. Copy it.
5. Open `js/config.js`, paste the address between the quotes of `LB_URL`, and save. Push to GitHub as usual.

To check the connection, open the in-game test menu and click **Test online save**. It sends one valid test score (name TST) and tells you whether Firebase accepted it; delete it in the Firebase Data tab afterwards. After that the Hall of Heroes shows everyone's scores. If you set this up before the Endless Arena existed, paste the new `firebase-rules.json` into the Rules tab again and publish; the arena scores need it. If the database cannot be reached, the game falls back to scores saved in that browser. To remove a bad score, delete it in the Firebase **Data** tab.

Limits: it shows the 500 most recent scores. Because the game runs in the player's browser, a determined person could still post a fake score; the rules cap the values but cannot prove they were earned.

### Endless Arena (bonus mode)

After you beat the game, a purple portal called **The Arena** appears in the camp. It is one big room. Each round spawns the guardians of one act together (act 1, 2, 3, 4, 5), then the loop repeats. Loop 1 spawns the act's two bosses, loop 2 spawns the main boss plus two grunt bosses, loop 3 plus three, and so on (all in `js/arena.js`: `arenaStage()`). Difficulty is set per round so it only ever goes up: rounds 1 to 5 grow 5% in life and 3% in damage each round, and from round 6 on every round is 12% tougher in life and 6% in damage than the one before, whichever act it is. The extra grunt bosses get about 43% of the main boss's life, so they grow each round too. Monsters never drop potions in the arena. Instead 15 health and 15 resource potions are placed alternately around the walls (`genArena()`), and between rounds you only recover half your life and resource. The run ends when you fall or leave by the portal, and your score is rounds cleared. Scores go to the second tab of the Hall of Heroes (`arena` in the online database).

### Player location on the leaderboard

On the name screen a checkbox offers to show the player's approximate location (city, region, country code). It is looked up from the player's connection with the free `ipwho.is` service (falling back to `ipapi.co`), and is only saved if the box stays ticked. It shows in a Location column that can be sorted. Stored fields: `c` (city), `r` (region), `cc` (country). If you set up Firebase earlier, paste the newest `firebase-rules.json` into the Rules tab again, otherwise scores save without location. Players' IP addresses are seen by the lookup service (as with any website they visit), and the shown location is public, so keep the checkbox wording clear. To turn the feature off, remove the `locLookup()` call in `showEntry()` in `js/ending.js` and the checkbox in `index.html`.

### Version name

`GAME_VERSION` in `js/config.js` is shown on the title screen and saved with every score, so the Hall of Heroes shows which version each score was set on. Change it each time you publish.

### Test menu (hidden)

Press the backtick key (`) in the game, or tap the hero name at the top left 5 times (phones), to open it. It can add levels, unseal all dungeons, heal, add gold, jump to any floor of any dungeon, go back to camp, or play the ending. A run that used it is marked as a test run and its score is only saved in that browser, never to the online leaderboard. Code: `js/debug.js`. To remove the menu, delete that file and its `<script>` line in `index.html`.

### Saved data

Only the deepest floor reached is saved, in the browser's `localStorage` under `dot-best`. There is no save and load for characters.
