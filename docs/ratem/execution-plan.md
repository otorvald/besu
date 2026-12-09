# Покроковий план реалізації та експериментів RATEM (Hyperledger Besu / QBFT)

**Джерело ТЗ:** [TZ_RATEM_experiments.md](../TZ_RATEM_experiments.md)  
**Робочий репозиторій:** `/home/maksym/besu` (гілка `feat/ratem-paper-experiments`)  
**Базовий опис стенду:** [ratem-design-and-testbed.md](ratem-design-and-testbed.md), [benchmark-results.md](benchmark-results.md)

---

## 0. Попередній аудит коду та стенду (`[ПЕРЕВІРИТИ]`)

| Пункт із ТЗ | Результат перевірки в коді / середовищі | Узгоджене рішення |
|---|---|---|
| `--poa-block-txs-selection-max-time` (`vanilla-timebound`, I1) | **Існує** у `MiningOptions.java` і `MiningConfiguration.java`. Задається у **відсотках від `blockPeriodSeconds`**, дефолт = **75%** (= 1500 мс при 2 с періоді). `QbftBesuControllerBuilder` задає `blockPeriodSeconds` на кожному блоці. `vanilla-unbounded` уже працює з дефолтним 75% (1500 мс), і все одно дає 27 с блоки, бо таймер обмежує лише цикл виконання tx у пам'яті лідера (без Bonsai state-root/persist та реплею валідаторів). | У E0.b підбираємо робочий відсоток `--poa-block-txs-selection-max-time` (сітка `10 / 20 / 30 / 50%` на `io_heavy_mixed`), щоб `vanilla-timebound` був сильною чесною базовою лінією. Фіксуємо обидва факти (дефолт 75% не рятує + поведінка підібраного відсотка). |
| Аномалія «рівно 5 000 tx у блоці vanilla» (розд. 7) | **Знайдено:** `TransactionPoolConfiguration.DEFAULT_MAX_PRIORITIZED_TRANSACTIONS = 5000` (обмеження пріоритезованого шару пулу в `AbstractPrioritizedTransactions.java`). | Документуємо точне посилання на код у `PROGRESS.md` та `REPORT.md`. |
| Ліміт газу блоку для QBFT (I1) | Задається через `gasLimit` у `genesis.json` (а також `--target-gas-limit`). | Окремий `genesis.json` і знімок мережі на кожен варіант із фіксованим `gasLimit` з 1-го блоку. |
| Таймер відбору tx і час імпорту блоку (I3) | `BlockTransactionSelector` міряє час лише при `maybeRatemContext.isPresent()`. Валідатори в QBFT виконують блок у `QbftBlockValidatorAdaptor.validateBlock()` (PREPARE) та `QbftBlockImporterAdaptor.importBlock()` (COMMIT). | Пасивні таймери `System.nanoTime()` + структуровані INFO-логи без зміни логіки валідації чи консенсусу. |
| Середовище | Диск: 152 ГБ вільно. На хості є `docker`, `perf`, `tc`, шрифт `Liberation Serif` (метричний еквівалент Times New Roman). | Віртуальне середовище `benchmark/.venv` із `numpy`, `scipy`, `matplotlib`, `pandas`. |

---

## Етап A. Підготовка коду, стенду та перевірка сумісності (P0)

1. **A0. Гілка, оточення, журнал прогресу:**
   - Гілка `feat/ratem-paper-experiments` від `feat/ratem-tx-selection`.
   - Python venv `benchmark/.venv` з усіма залежностями (`requirements.txt`).
   - Ініціалізація `benchmark/PAPER_RUNS/PROGRESS.md`.
2. **A1. Базові лінії та маніфести (I1 + I8):**
   - Per-variant `gasLimit`, `per_node_args` (для E11), шаблони V6 (`vanilla-unbounded`, `vanilla-gas-io`, `vanilla-gas-tr`, `vanilla-timebound`, `ratem-4000`, `ratem-8000`, `ratem-cal`).
   - `manifest.json` для кожного прогону з версіями, хешами genesis/load/alpha, параметрами заліза/ОС/cgroup/netem, статусом `valid`/`invalid`.
3. **A2. Інструментування Besu та стенду (I3):**
   - Java: таймер відбору в `BlockTransactionSelector` для vanilla; режим `--Xratem-measure-only` (трейсер без бюджету і пересортування); пасивні таймери `validateBlock` і `importBlock` у QBFT-адаптерах.
   - Python: парсинг логів по кожній ноді і блоку → `blocks.csv` (час відбору лідера, вектор ресурсів, час валідації й імпорту на кожному валідаторі), `txs.csv` (з комісією, відправником, статусом, затримкою), Docker cgroup v2 метрики.
4. **A3. Режим `ratem-cal` і калібрування (I2):**
   - Java: `--Xratem-time-budget-ms` (дефолт 1600 мс), `--Xratem-alpha-file` (JSON з 5 параметрами), `RatemTimeModel`, підтримка часового бюджету в `RatemResourceBudgetTransactionSelector` і `RatemCandidateOrdering`, юніт-тести.
   - Python: `benchmark/calibrate_alpha.py` (NNLS через `scipy.optimize.nnls`, $R^2$, залишки, `fit.png`, `calibration_report.md`).
5. **A4. Нові сценарії та генератор навантаження (I4):**
   - Калібрування `N` для `cpu(N)` під газ `io_write(100)`.
   - Сценарії `io_heavy_mixed`, `transfers_only`, `io_write_heavy`, `cpu_heavy`, `phased_mix` (4 рівні фази), `read_heavy` (P2), `starvation` (P2).
   - Фіксовані файли попередньо підписаних навантажень із SHA-256 у маніфесті, контроль точності інтенсивності ±2%.
6. **A5. Пришвидшення прогонів (I11):**
   - Знімки мережі (genesis + задеплоєний `LoadTargets` + префіл `io_read`), копіювання перед кожним прогоном.
   - Уніфікована процедура page cache (`sync` + однакове копіювання), запис у маніфест.
   - 90 с навантаження / 15 с прогрів / ≤ 30 с drain (60 с для E0), цензурований drain (`>= 30s`) і фіксований горизонт включення.
7. **A6. Аналітичний конвеєр `benchmark/analyze_paper.py` (I9):**
   - 5 перевірок цілісності кожного прогону (позначення `invalid` без видалення).
   - Зведення `runs.csv`, `blocks.csv`, `txs.csv`.
   - Статистика на рівні прогону: медіана/IQR, середнє ± SD, 95% бутстреп-ДІ різниці медіан (10 000 повторів), Манн–Уїтні, Cliff's $\delta$, поправка Голма, перевірка правила адаптивних повторів.
   - Рисунки 1–4 (matplotlib, відтінки сірого, serif/Times New Roman, 300 dpi, PNG + SVG) і Таблиці 1–3 (MD + CSV).
8. **A7. Тести, E11 та контрольна точка G1 (I10):**
   - Перезбірка Besu (`installDist`), усі Java-тести RATEM + `MiningOptionsTest`, перезбірка Docker-образу.
   - E11 (змішана мережа: 1 нода `ratem-8000` + 3 vanilla, 2 прогони): 0 розгалужень, 0 невалідних блоків.
   - `smoke` на кожному варіанті + прогін `analyze_paper.py`.
   - **G1 (авто):** усі тести зелені, усі `smoke` валідні, є час імпорту й вектор ресурсів, E11 чистий, час 90-с прогону ≤ 4 хв.

---

## Принцип нарізки на сесії (≤ 30–40 хв) і стійкість до переривань

- Кожен запуск оркестратора `benchmark/run_paper_stage.py --stage <BATCH>` розрахований на **20–40 хв** (8–12 прогонів).
- **Автоматичний resume:** якщо `<run_id>/manifest.json` уже існує зі статусом `valid`, прогін пропускається; якщо прогін був перерваний або `invalid`, невдала спроба зберігається з суфіксом `_invalid_tryN` (не видаляється, згідно з п. 0.4 ТЗ) і виконується перезапуск.
- **Фіксація після кожного прогону:** після кожного окремого прогону автоматично дописується рядок у `benchmark/PAPER_RUNS/PROGRESS.md`, а після кожного батча формується проміжний звіт `benchmark/PAPER_RUNS/stages/<BATCH>.md`.
- Кожну нову сесію (після вимкнення ПК або вичерпання лімітів) достатньо почати з читання `benchmark/PAPER_RUNS/PROGRESS.md` і запуску наступного незавершеного `<BATCH>`.

---

## Етап B. Калібрування E0 (P0, 3 батчі по 20–40 хв)

1. **B1 (`E0_a`, ≈ 20 хв):** 8 прогонів (2×4 суміші: `transfers_only`, `io_write_heavy`, `cpu_heavy`, відкладена `io_heavy_mixed`, 100 tx/s, 60 с, `--Xratem-measure-only`) + автоматичний запуск `calibrate_alpha.py` → `calibration/alpha_ccd1.json`, `calibration_report.md`, `fit.png`.
2. **B2 (`E0_b`, ≈ 35–40 хв):** 14 прогонів vanilla для пошуку $G_{\text{io}}$ і $G_{\text{tr}}$ (сітка 15/30/60/120/240 Mgas + 2 уточнення, 150 tx/s, 60 с) + 4 прогони `--poa-block-txs-selection-max-time` (10/20/30/50%) для `vanilla-timebound` → `calibration/e0b_baselines.md`.
3. **B3 (`E0_c`, ≈ 30 хв):** 12 прогонів (бінарний пошук, 4 кроки, 60 с) для визначення місткостей `vanilla-gas-io`, `ratem-cal`, `vanilla-gas-tr` → `calibration/e0c_capacities.md` + **автоперевірка G2**.
4. **G2 (авто):** $G_{\text{io}}$, $G_{\text{tr}}$ і місткості знайдено; $R^2_{\text{train}} \ge 0{,}8$, медіанна похибка на `io_heavy_mixed` ≤ 15% (p95 ≤ 30%).

---

## Етап C. Пілот і контрольна точка G3 (P0, 1 батч ≈ 35 хв)

1. **C1 (`pilot`, ≈ 35 хв):** 1 повтор E1 (6 варіантів) + 1 повтор E3b (4 варіанти) = 10 прогонів.
2. **C2:** запуск `analyze_paper.py`, звірка `vanilla-unbounded` і `ratem-8000` із прогонами 2026-11-02, генерація `benchmark/PAPER_RUNS/PILOT_REPORT.md` з усіма 6 напрямковими перевірками, чернетками рисунків/таблиць і прогнозом часу етапу D.
3. **G3 (людина — ОБОВ'ЯЗКОВА ЗУПИНКА):** чекаємо підтвердження автора перед етапом D.

---

## Етап D. Основна серія P0 (нарізано на батчі по 30–40 хв)

Автоматичні умови зупинки (розд. 3.2), чергування варіантів блоками, адаптивне правило повторень (розд. 3.4), проміжний аналіз і запис у `stages/<BATCH>.md` після кожного батча:
- **D1 (`E1_p1`, `E1_p2`, `E1_p3` — по 12 прогонів ≈ 35–40 хв кожен):** `io_heavy_mixed`, 300 tx/s, V6, повтори 2–7 (повтор 1 з пілоту; за потреби адаптивний батч `E1_adapt`).
- **D2 (`E3b_p1`, `E3b_p2` — по 12 прогонів ≈ 35–40 хв кожен):** `phased_mix`, 80% місткості, 4 варіанти, повтори 2–7 (за потреби `E3b_adapt`).
- **D3 (`E3_tr_p1`, `E3_tr_p2`, `E3_io_p1`, `E3_io_p2`, `E3_cpu_p1`, `E3_cpu_p2` — по 10–12 прогонів ≈ 30–38 хв):** `transfers_only`, `io_write_heavy`, `cpu_heavy`, 80% місткості, 4 варіанти, 5 повторів (60 прогонів).
- **D4 (`E2_p1`, `E2_p2` — 15 + 10 прогонів ≈ 30–40 хв):** `io_heavy_mixed`, 80% місткості, V6 без `ratem-4000`, 5 повторів (25 прогонів).
- **D5 (`E4_p1`, `E4_p2` — по 12 прогонів ≈ 35–40 хв):** `io_heavy_mixed`, 300 tx/s, 5 бюджетів `io-write` + 3 часові бюджети `ratem-cal`, 3 повтори (24 прогони).
- **D6 (`E5_p1`, `E5_p2` — 9 + 6 прогонів ≈ 25–30 хв):** `transfers_only`, 80% місткості, `vanilla-gas-tr`, `ratem-cal`, measure-only, 5 повторів (15 прогонів).

---

## Етап E. Додатково P1 (та опційно P2) (3 батчі по 30 хв)

1. **E1 (код I5 + I6):** `iproute2`/`iputils-ping` у Dockerfile, `--netem-delay-ms`/`--netem-jitter-ms` з перевіркою `ping`, `--nodes`/`--cores-per-node`/`--ccd`, опційний `perf stat` для LLC-промахів.
2. **E2 (`E9`, ≈ 32 хв):** кеш L3 CCD0 vs CCD1, 10 прогонів.
3. **E3 (`E7_p1`, `E7_p2` — по 9 прогонів ≈ 30 хв кожен):** мережева затримка `netem` 0/50/100 мс, 18 прогонів.
4. **E4 (P2, за наявності часу):** `E6` (`starvation`, 9 прогонів ≈ 30 хв), I7 (`--kill-node`), E8/E10/`read_heavy`.

---

## Етап F. Фінальний аналіз, звіт та архів (P0)

1. **F1:** відтворення всіх таблиць і графіків однією командою `analyze_paper.py`.
2. **F2:** написання `benchmark/PAPER_RUNS/REPORT.md` із висновками по H1–H7 та розділом «Аномалії та обмеження».
3. **F3:** перевірка чек-листа розд. 7, `git diff` (відсутність змін валідації/консенсусу), архів `benchmark/PAPER_RUNS.tar.zst` без великих сирих логів.
