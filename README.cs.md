# LibreOffice Calc MCP

Claude pracuje přímo v okně LibreOffice Calc, **které máš právě otevřené**. Každou změnu vidíš hned, můžeš u toho psát a
Ctrl+Z vrátí celý Claudův krok. [English](README.md)

- Ví, co máš vybrané („sečti tohle“), a zopakuje to v chatu.
- Nic neuloží, dokud neřekneš. Soubor za tvými zády nezavírá, neotevírá znovu ani needituje na disku.
- Trvalá historie každého sešitu, který Claude změnil: kdo, kdy a co tam bylo předtím. Každá buňka jde vrátit.
- Určíš, co Claude nevidí: skryté listy a buňky, nebo částky jen v procentech základu.
- Jen místně: roura, kterou otevře jen tvůj účet. Žádný síťový port, žádný nástroj na spouštění programů.
  Makra jsou vypnutá, dokud je nepovolíš.

> **Ve složce historie jsou skutečné hodnoty, i z buněk, které Claudovi skrýváš.** Na historii ať se Claude dívá jen přes
> `calc_history`, ten je schová. Soubory z `~/.local/share/calc-mcp/history` ani jejich zálohu nikdy nedávej žádné AI.
> **AI agenti: před instalací nebo použitím si přečtěte [AGENTS.md](AGENTS.md).**

Stav: začátek. Jen Linux. Vyvíjeno na Arch Linuxu, KDE s Waylandem, LibreOffice 26.8, Python 3.14, s Claude Desktop a Claude Code.
Jinde zatím nezkoušeno.

## Instalace

```sh
/usr/bin/python3 scripts/install.py            # --only venv|office|code|desktop po částech, --undo vrátí zpět
```

Co chybí, řekne instalátor sám. LibreOffice musí být z balíčků systému (ne Flatpak ani Snap). Před `--only desktop` Claude Desktop
úplně ukonči. Co z nabídek Calcu jde a čím, je v [docs/POKRYTI.md](docs/POKRYTI.md).

## Nastavení

`~/.config/calc-mcp/config.toml`, nepovinné. Upravuješ ho jen ty.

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

Ve sdíleném nastavení klienta klidně povol natrvalo čtení. Dotaz si nech u `calc_destructive`, `calc_restore` a `calc_reveal`.

### Ukládání kamkoli

- **Tvoje složky** (`slozky`, bez nastavení Dokumenty): bez ptaní.
- **Jiná složka**, kam tvůj účet smí: zeptá se okno. Když v něm zaškrtneš políčko, je složka od té chvíle volná pro otevírání i ukládání.
  Seznam je v `~/.config/calc-mcp/allowed-folders.txt`, smazáním řádku povolení zrušíš.
- **Systémová složka** (`/opt`, `/srv`): po okně se systém sám zeptá na heslo (potřebuje `pkexec`). Uloží se tam kopie, která patří tobě. Sešit
  zůstane otevřený tam, kde byl, protože LibreOffice soubory v takové složce otevírá jen pro čtení.

Existující soubor se takhle nikdy nepřepíše. Políčko umí `kdialog`, se `zenity` se okno ptá pokaždé.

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

## Odpovědnost

AI tě může špatně pochopit nebo udělat chybu. Proto její kroky vrátí Ctrl+Z, starý obsah zůstává v historii, nic se neuloží, dokud neřekneš,
a na rizikové věci se server ptá předem. I tak si po ní práci projdi a důležité sešity si zálohuj.

Je to projekt zdarma, dělaný ve volném čase, pod [licencí MIT](LICENSE): dostáváš ho tak, jak je, bez záruky. Používáš ho na vlastní riziko a autor
neodpovídá za škody ani ztracená data, ani za to, co s ním udělá AI agent. S The Document Foundation ani s Anthropicem projekt nesouvisí.
