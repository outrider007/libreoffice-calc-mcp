# LibreOffice Calc MCP

[![M8ven Score](https://m8ven.ai/badge/mcp/outrider007-libreoffice-calc-mcp-9n6s77?v=ccb748390ae7187a76aa2389d9561ea8)](https://m8ven.ai/mcp/outrider007-libreoffice-calc-mcp-9n6s77?s=readme)

MCP server pro **Linux a Windows**: Claude pracuje přímo v okně LibreOffice Calc, **které máš právě otevřené** (`.ods`, `.xlsx`). Každou změnu vidíš hned,
můžeš u toho psát a Ctrl+Z vrátí celý Claudův krok. [English](README.md)

![Claude doplní do otevřené tabulky sloupec, součty a graf, zatímco uživatel píše vedle; skrytá buňka zůstane skrytá a Ctrl+Z změnu vrátí](docs/demo.gif)

*Skutečné okno Calcu a skutečné nástroje, vymyšlená data. Řádky chatu a popisky jsou jen ukázka.*

Umí jednu věc, tabulky, a je pro lidi, kterým záleží na tom, co v nich mají. (Na Writer nebo Impress použij obecný MCP server pro LibreOffice.)

- **Ty určíš, co tyhle nástroje Claudovi ukážou.** Skryješ listy a buňky, nebo ukážeš částky jen v procentech základu.
- **Starý obsah zůstává.** Každá Claudova změna se natrvalo zapíše i s tím, co tam bylo předtím, a přežije zavření sešitu. Obsah každé změněné
  buňky jde vrátit.
- **Samo se nic neuloží.** Soubor se za tvými zády nezavírá, neotevírá znovu ani neupravuje na disku.
- **Žádný síťový port.** Server mluví s LibreOffice přes rouru v tvém počítači, kterou jiné účty neotevřou. Žádný nástroj nespouští programy,
  makra jsou vypnutá, dokud je nepovolíš, a na novou složku se tě nejdřív zeptá.
- **Většina Calcu:** vzorce, formáty, tabulky, grafy, kontingenční tabulky, obrázky, filtry, tisk, PDF ([přehled](docs/POKRYTI.md)).
- Ví, co máš vybrané („sečti tohle“), a zopakuje to v chatu.

**Dobré vědět:** co Claude ze sešitu přečte, jde do Anthropicu, stejně jako všechno ostatní, co Claudovi ukážeš. Na to, co tam jít nemá, jsou
pravidla soukromí. Claude, který smí číst tvoje soubory (třeba Claude Code), by si ale sešit mohl otevřít sám. Jak tomu zabránit a co ještě
pravidla neumí, je v [SECURITY.md](SECURITY.md) (anglicky).

Stav: začátek. Vyvíjeno na Arch Linuxu, KDE s Waylandem, LibreOffice 26.8, Python 3.14, s Claude Desktop a Claude Code. Jinde zatím nezkoušeno.

**Windows je novinka.** Testy procházejí na Windows 10 s LibreOffice 26.8. Zatím nevyzkoušeno: Windows 11, účet bez práv správce a samotné aplikace
Claude. Historie se na Windows nedá zamknout, viz [níže](#zámek-historie-nepovinné).

## Instalace

**AI agenti: nejdřív si přečtěte [AGENTS.md](AGENTS.md).**

Potřebuješ LibreOffice z balíčků systému (ne Flatpak ani Snap), který jsi už aspoň jednou spustil, Python 3.11+ s modulem `uno` pro
`/usr/bin/python3` (Debian a Ubuntu: `python3-uno python3-venv`), `pdftoppm` (poppler) a `kdialog` nebo `zenity` na dotazy. Claude Desktop
předem úplně ukonči, jinak se jeho část přeskočí.

```sh
git clone https://github.com/outrider007/libreoffice-calc-mcp && cd libreoffice-calc-mcp
/usr/bin/python3 scripts/install.py
```

Co chybí, řekne instalátor sám. Roota nepotřebuje. Vytvoří prostředí Pythonu v `~/.local/share/calc-mcp` s balíčky z PyPI, zapne v LibreOffice
rouru, zaregistruje server v Claude Code a Claude Desktop a do Claude Code přidá pravidla (na skryté hodnoty a makra se vždy ptát, složku
historie nikdy nečíst). Změněné soubory nastavení zálohuje vedle původních. `--only venv|office|code|desktop` udělá jen část, `--undo` vše vrátí.

### Windows

Potřebuješ jen [LibreOffice](https://cs.libreoffice.org) 26.8 (64bitový), který jsi už aspoň jednou spustil. Python má svůj. Zavři LibreOffice, úplně
ukonči Clauda. Soubory stáhni přes `git clone` jako výše, nebo
[jako ZIP](https://github.com/outrider007/libreoffice-calc-mcp/archive/refs/heads/main.zip) a rozbal. Pak v PowerShellu v té složce spusť:

```powershell
& "C:\Program Files\LibreOffice\program\python.exe" scripts\install.py
```

Udělá totéž co výše. Balíčky, nastavení (`config.toml`) i historie jsou v `%USERPROFILE%\.calc-mcp`. Kde se tu píše `/usr/bin/python3`, použij
program výše, a místo `~/.config/calc-mcp` a `~/.local/share/calc-mcp` hledej tam.

### Potom

**První zkouška:** spusť Clauda, otevři sešit v Calcu, vyber pár čísel a napiš *„sečti tohle“*.

**Nová verze:** ukonči Clauda, `git pull && /usr/bin/python3 scripts/install.py` a Clauda zase spusť.

Seznam nástrojů je v [anglickém README](README.md#tools) a na [Glamě](https://glama.ai/mcp/servers/outrider007/libreoffice-calc-mcp).

## Nastavení

`~/.config/calc-mcp/config.toml`, nepovinné. Upravuješ ho jen ty. Na Windows piš cesty s `/`, třeba `"C:/Users/ty/Documents"`.

```toml
slozky = ["~/Dokumenty"]                    # tady otevírá a ukládá bez ptaní, jinde se zeptá
makra = false                               # true: Claude smí psát makra a spouštět je, každé spuštění potvrdíš
# makra_bez_dotazu = true                   # spustit bez dotazu, hlídají už jen oprávnění v aplikaci Claude

[[soukromi]]
sesit = "denik*.ods"
skryte = ["Osobní", "Účet!D1:D5"]           # celý list, nebo buňky

[[soukromi.procenta]]
bunky = "Obchody[Zisk]"                     # sloupec pod nadpisem, přežije vložené řádky i sloupce
zaklad = "Účet!B1"                          # 100 %; skryje se sám i s buňkami, ze kterých se počítá
# povolit_zapis = true                      # viz níže
```

Když se zisk počítá z buněk, které Claude vidí (cena × kusy), procento by prozradilo velikost účtu. Takové buňky se proto
ukazují jako `•••`. Buď skryj i ceny nebo kusy, nebo přidej `povolit_zapis = true`: procenta se ukážou a Claude tam smí i
psát, ale účet si z nich může dopočítat.

V aplikaci Claude můžeš natrvalo povolit nástroje, které jen čtou: `calc_status`, `calc_read`, `calc_find`, `calc_snapshot`, `calc_goal_seek`,
`calc_changes`, `calc_history`. Dotaz si nech u `calc_destructive`, `calc_restore` a `calc_reveal`.

> **Ve složce historie jsou skutečné hodnoty, i z buněk, které Claudovi skrýváš.** Na historii ať se Claude dívá jen přes
> `calc_history`, ten je schová. Soubory z `~/.local/share/calc-mcp/history` ani jejich zálohu nikdy nedávej žádné AI.

### Ukládání kamkoli

- **Tvoje složky** (`slozky`, bez nastavení Dokumenty): bez ptaní.
- **Jiná složka**, kam tvůj účet smí: zeptá se okno. Když v něm zaškrtneš políčko, je složka od té chvíle volná pro otevírání i ukládání.
  Seznam je v `~/.config/calc-mcp/allowed-folders.txt`, smazáním řádku povolení zrušíš.
- **Systémová složka** (`/opt`, `/srv`): po okně se systém sám zeptá na heslo (potřebuje `pkexec` a coreutils 9.5 nebo novější). Uloží se tam kopie, která patří tobě. Sešit
  zůstane otevřený tam, kde byl, protože LibreOffice soubory v takové složce otevírá jen pro čtení.

Existující soubor se takhle nikdy nepřepíše. Políčko umí `kdialog`, se `zenity` se okno ptá pokaždé.

Na Windows server odmítne složky, kam smí jen správce, a také síťové (`\\server\slozka`), pokud nejsou ve `slozky`.

## Když něco nejde

- **„LibreOffice neběží“**, a přitom běží: spusť `scripts/install.py --only office` a jednou Calc zavři a otevři.
- **Claude nevidí nástroje:** Claude Desktop úplně ukonči (i z lišty) a spusť znovu, v Claude Code pomůže `/mcp`.
- **Volání vypršelo:** v LibreOffice nejspíš čeká okno na tvoji odpověď. Zavři ho, změna se vrátila.
- **Sešit se odmítá číst:** pravidlo soukromí nic nenašlo, třeba po přejmenování nadpisu. Hláška řekne které.
- **Po přechodu na nový Python:** `scripts/install.py --only venv`.
- **Odinstalace:** nejdřív `scripts/lock_history.py --unlock` (jestli máš zámek), pak `scripts/install.py --undo`. Historie zůstane
  v `~/.local/share/calc-mcp/history`, smazat ji můžeš sám.

## Zámek historie (nepovinné)

```sh
sudo /usr/bin/python3 -I scripts/lock_history.py --test        # vyzkouší v dočasné složce a uklidí po sobě
sudo /usr/bin/python3 -I scripts/lock_history.py --install     # zamkne a nové soubory zamyká každou minutu
sudo /usr/bin/python3 -I scripts/lock_history.py --unlock      # zruší, třeba když dojde místo
```

Do historie pak jde jen přidávat. Smazat ani přepsat ji nemůže Claude, server ani jiný program pod tvým účtem, jen root.

**Jen na Linuxu.** Na Windows může historii smazat kterýkoli tvůj program i AI agent, který smí na tvoje soubory. Změněný řádek se pozná i tam. Když ti na
historii záleží, zálohuj si `%USERPROFILE%\.calc-mcp\history`.

## Odpovědnost

AI tě může špatně pochopit nebo udělat chybu. Proto její kroky vrátí Ctrl+Z (kromě pár věcí, třeba nastavení stránky a kódu maker),
starý obsah zůstává v historii a před rizikovými nástroji se aplikace Claude zeptá, pokud jí ten dotaz necháš zapnutý. I tak si po ní práci projdi a důležité sešity si zálohuj.

Je to projekt zdarma, dělaný ve volném čase, pod [licencí MIT](LICENSE): dostáváš ho tak, jak je, bez záruky. Používáš ho na vlastní riziko a autor
neodpovídá za škody ani ztracená data, ani za to, co s ním udělá AI agent. S The Document Foundation ani s Anthropicem projekt nesouvisí.
