#!/usr/bin/env python3
"""Keep AdZero's rejecting DNS policy ahead of existing broad rule-set policies."""
from pathlib import Path
import sys

ANCHOR = "\t\t\tconfig = lib.mihomo(config, provider, false);\n"
MARKER = '// AX6000: preserve native DNS policy priority and reversible ownership.'
PATCH = '''\t\t\tif (!split_enabled) {
\t\t\t\t// AX6000: preserve native DNS policy priority and reversible ownership.
\t\t\t\t// Nikki deep-merges maps: a new mixin key otherwise lands after broad
\t\t\t\t// cn/geolocation rule sets, which Mihomo matches before the reject rule.
\t\t\t\tlet own = 'rule-set:adzero-dns', ordered = {};
\t\t\t\tordered[own] = config.dns['nameserver-policy'][own];
\t\t\t\tlet effective_policy = effective.dns?.['nameserver-policy'] ?? {};
\t\t\t\tfor (let key in keys(effective_policy))
\t\t\t\t\tif (key != own) ordered[key] = effective_policy[key];
\t\t\t\tconfig.dns['nameserver-policy'] = ordered;
\t\t\t\t// Preserve the already effective values in the mixin, without enabling
\t\t\t\t// previously inactive UCI examples. All flags restore on pause/disable.
\t\t\t\tlet policy_sections = [];
\t\t\t\tuci.foreach('nikki', 'nameserver_policy', s => {
\t\t\t\t\tif (s.enabled == '1') push(policy_sections, s['.name']);
\t\t\t\t});
\t\t\t\tfor (let section in policy_sections) setting('nikki', section, 'enabled', '0');
\t\t\t\tsetting('nikki', 'mixin', 'dns_nameserver_policy', '1');
\t\t\t}
'''
RESTART = "\tif (restart_service(plugin) != 0) die('Proxy restart failed');\n"
CACHE_HOOK = '''\t// AX6000 private deployment: invalidate answers admitted during provider loading.
\tif (plugin == 'nikki' && fs.access(root + '/etc/ax6000-private/controller.curl', 'r'))
\t\tcapture(['/bin/sh', root + '/etc/nikki/scripts/adzero-cache-sync.sh']);
'''


def patched(text):
    if MARKER in text:
        assert text.count(PATCH) == 1, 'Existing local patch differs'
    else:
        assert text.count(ANCHOR) == 1, 'AdZero Nikki adapter changed; review before applying'
        text = text.replace(ANCHOR, ANCHOR + PATCH)
    if 'AX6000 private deployment:' in text:
        assert text.count(CACHE_HOOK) == 1, 'Existing cache hook differs'
    else:
        assert text.count(RESTART) == 1, 'AdZero restart boundary changed'
        text = text.replace(RESTART, RESTART + CACHE_HOOK)
    return text


if __name__ == '__main__':
    path = Path(sys.argv[1])
    path.write_text(patched(path.read_text()))
