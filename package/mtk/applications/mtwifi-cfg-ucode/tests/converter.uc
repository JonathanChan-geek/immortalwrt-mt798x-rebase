'use strict';

import * as fs from 'fs';
import * as datconf from 'datconf';
import { convert } from 'mtwifi.converter';
import { defs } from 'mtwifi.defaults';

// TEST_DAT is a disposable file supplied by the runner, never a radio profile.
function check(ok, message) {
	if (!ok) die(message + "\n");
}

function fixture() {
	return {
		config: {
			dbdc_main: true, band: "5g", htmode: "HE160",
			channel: 36, beacon_int: 100
		},
		interfaces: {}
	};
}

function roundtrip(dat) {
	check(fs.writefile(TEST_DAT, "Default\n") != null, "create fixture DAT");
	let ctx = datconf.open(TEST_DAT);
	check(ctx != null, "open fixture DAT");
	check(ctx.merge(dat) && ctx.commit(), "commit fixture DAT");
	ctx.close();
	ctx = datconf.open(TEST_DAT);
	check(ctx != null, "reopen fixture DAT");
	let result = ctx.getall();
	ctx.close();
	return result;
}

let cases = [
	{ name: "boolean on", value: true, expected: "1" },
	{ name: "boolean off", value: false, expected: "0" },
	{ name: "numeric on", value: 1, expected: "1" },
	{ name: "numeric off", value: 0, expected: "0" },
	{ name: "text on", value: "1", expected: "1" },
	{ name: "text off", value: "0", expected: "0" },
	{ name: "missing defaults on", missing: true, expected: "1" },
	{ name: "null defaults on", value: null, expected: "1" }
];

for (let c in cases) {
	let cfg = fixture();
	if (!c.missing) cfg.config.whnat = c.value;
	let dat = convert(cfg);
	check(dat.WHNAT === c.expected, c.name + ": numeric DAT string required");
	check(dat.BeaconPeriod === "100", c.name + ": canonical beacon string");
	let saved = roundtrip(dat);
	let repeated = convert(cfg);
	for (let key in defs.REINSTALL_CFGS) {
		// Exactly the comparison used by config.uc's dat_diff().
		if (exists(repeated, key))
			check(!(repeated[key] != saved[key]), c.name + ": repeated reload key " + key);
	}
	print("PASS " + c.name + " and DAT round trip\n");
}

let on = fixture();
on.config.whnat = true;
let off = fixture();
off.config.whnat = false;
let on_dat = convert(on);
let off_dat = convert(off);
check(on_dat.WHNAT != roundtrip(off_dat).WHNAT, "off to on must reload");
check(off_dat.WHNAT != roundtrip(on_dat).WHNAT, "on to off must reload");
check(on_dat.WHNAT != roundtrip({ WHNAT: "true" }).WHNAT, "legacy true text must reload once");
print("PASS real transitions and legacy-text migration\n");

let sibling = fixture();
sibling.config.dbdc_main = false;
sibling.config.whnat = true;
check(!exists(convert(sibling), "WHNAT"), "secondary radio must not override chip config");
let no_beacon = fixture();
delete no_beacon.config.beacon_int;
check(convert(no_beacon).BeaconPeriod === "100", "missing beacon default");
let zero_beacon = fixture();
zero_beacon.config.beacon_int = 0;
check(convert(zero_beacon).BeaconPeriod === "0", "explicit numeric zero is not missing");
print("PASS secondary-radio scope and non-boolean chip settings\n");
fs.unlink(TEST_DAT);
print("All converter regression checks passed.\n");
