# Check WHNAT conversion without restarting Wi-Fi

Run on a system with ucode, ucode-mod-fs, ucode-mod-datconf and the installed mtwifi schema. Supply the candidate module directory through -L; no driver setup or live radio profile is opened.

From this package directory:

    fixture=$(mktemp /tmp/mtwifi-converter.XXXXXX)
    trap 'rm -f "$fixture"' EXIT
    ucode -L "$PWD/files/usr/share/ucode/*.uc" \
      -D TEST_DAT="$fixture" tests/converter.uc

The checks cover boolean/numeric/text on and off, absent/null defaults, real on/off transitions, one-time migration from legacy WHNAT=true, secondary-radio scope, and chip-wide numeric values. They commit and reopen a disposable DAT through the actual library, then use config.uc's reload-key comparison to verify unchanged configuration does not request another module reload.

The live converter may have local migration overrides. Patch that file in place rather than replacing it wholesale with this public source. The WHNAT fix is the same in both variants.
