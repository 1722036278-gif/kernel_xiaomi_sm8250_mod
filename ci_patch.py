#!/usr/bin/env python3
"""Patch the kernel tree before building an elish (sm8250, 4.19) MIUI kernel.

What it does, in order:

  1. build.sh : '-d KSU_SUSFS_SUS_PATH'   -> '-e KSU_SUSFS_SUS_PATH'
  2. build.sh : '-d KSU_SUSFS_SUS_SU'     -> '-e ...'   (only if SUS_SU_FLAG)
  3. build.sh : comment out the whole AOSP build block (MIUI image only)
  4. build.sh : disable the '-perf' -> '-<date>-<sha>-perf' localversion sed
  5. defconfig: pin CONFIG_LOCALVERSION so /proc/version matches the stock ROM
  6. Makefile : SUBLEVEL 325 -> 157
  7. scripts/setlocalversion: emit nothing (drops the git suffix and the
     dirty-tree '+' marker that would otherwise trail the release string)

Goal: uname -r and /proc/version both read
    4.19.157-perf-gf8cf95f4dc15
which is exactly what the stock Android 13 elish kernel reports, so the
'uname vs /proc/version mismatch' tell disappears.

Every step fails loudly: a silent no-op can never ship a kernel again.
"""
import os
import re
import sys

STOCK_LOCAL_VERSION = '-perf-gf8cf95f4dc15'
STOCK_SUBLEVEL = '157'


def die(msg):
    sys.exit('FATAL: ' + msg)


DEV = os.environ.get('DEV', 'elish').strip() or 'elish'
report = []

# ---------------------------------------------------------------- build.sh --
p = 'build.sh'
if not os.path.exists(p):
    die('build.sh not found')
s = open(p, encoding='utf-8').read()

n0 = s.count('-d KSU_SUSFS_SUS_PATH')
s = s.replace('-d KSU_SUSFS_SUS_PATH', '-e KSU_SUSFS_SUS_PATH')
report.append('SUS_PATH -d -> -e : %d occurrence(s)' % n0)
if n0 < 1:
    die('pattern "-d KSU_SUSFS_SUS_PATH" not found in build.sh')

if os.environ.get('SUS_SU_FLAG', '').strip().lower() in ('1', 'true', 'yes'):
    n1 = s.count('-d KSU_SUSFS_SUS_SU')
    s = s.replace('-d KSU_SUSFS_SUS_SU', '-e KSU_SUSFS_SUS_SU')
    report.append('SUS_SU  -d -> -e : %d occurrence(s)' % n1)
    if n1 < 1:
        die('pattern "-d KSU_SUSFS_SUS_SU" not found in build.sh')
    # SukiSU 的 kernel/Kconfig 里:
    #   config KSU_SUSFS_SUS_SU
    #       depends on KSU_SUSFS && KPROBES && HAVE_KPROBES && KPROBE_EVENTS
    # 不先把 kprobes 打开，syncconfig 会把这个选项当成"依赖不满足"直接丢掉，
    # 于是编出一个写着 SUS_SU 却没有实现的半残内核（v5 就是这么卡死的）。
    pat = re.compile(r'^([ \t]*)-e KSU_SUSFS_SUS_SU', re.M)
    n1b = len(pat.findall(s))
    if n1b < 1:
        die('no "-e KSU_SUSFS_SUS_SU" line to attach kprobe enables to')
    s = pat.sub(
        r'\1-e KPROBES -e HAVE_KPROBES -e KPROBE_EVENTS -e HAVE_KPROBE_EVENTS '
        '\\\\\n'
        r'\1-e KSU_SUSFS_SUS_SU',
        s)
    report.append('KPROBES/KPROBE_EVENTS enabled before SUS_SU: %d site(s)' % n1b)

# ---------------------------------------------------------- 模块兼容性补丁 --
# 本机 /vendor/lib/modules 下 46 个原厂 .ko 的 vermagic 是
#   4.19.157-perf-gf8cf95f4dc15 SMP preempt mod_unload modversions aarch64
# 而我们没有原厂 genksyms 的符号 CRC（无 root 读不出 lcd.ko 里的 __versions），
# 所以必须：
#   a) 关掉 CONFIG_MODVERSIONS —— 否则 check_version() 逐符号比 CRC，必然 disagrees；
#   b) 把 vermagic 里的 "modversions " 手工补回去 —— 否则 vermagic 字符串对不上，
#      模块同样拒绝加载（"version magic ... should be ..."）。
# 两个条件缺一不可，v9 就是只做了 SUS_SU、MODVERSIONS 仍为 y，刷进去后
# dmesg 30 行 "disagrees about version of symbol module_layout"，lsmod 全空，
# 音频/相机/Wi‑Fi 等一堆 dlkm 全挂。

pat2 = re.compile(r'^([ \t]*)-e KSU_MANUAL_HOOK', re.M)
n2 = len(pat2.findall(s))
s = pat2.sub(
    r'\1-d MODVERSIONS \\\n'
    r'\1-e DYNAMIC_DEBUG \\\n'
    r'\1-e KSU_MANUAL_HOOK', s)
if n2 < 1:
    die('no "-e KSU_MANUAL_HOOK" line to attach MODVERSIONS disable to')
report.append('MODVERSIONS disabled at %d site(s)' % n2)

# v10 教训：原厂配置里 CONFIG_DYNAMIC_DEBUG=y，我们关掉后
# __dynamic_pr_debug / __dynamic_dev_dbg 没有导出，46 个 vendor .ko 里
# q6_pdr_dlkm / snd_event_dlkm 等直接 "Unknown symbol ... (err -2)" 加载失败，
# lsmod 只剩 sla，音频/相机/Wi‑Fi 全挂。DYNAMIC_DEBUG 依赖 DEBUG_FS，
# 4.19 没有 DYNAMIC_DEBUG_CORE，所以只补这一个开关。
pat3 = re.compile(r'^([ \t]*)-e DYNAMIC_DEBUG\b', re.M)
n3 = len(pat3.findall(s))
if n3 < 1:
    die('DYNAMIC_DEBUG 未插入 build.sh')
report.append('DYNAMIC_DEBUG enabled at %d site(s)' % n3)

vm = 'include/linux/vermagic.h'
if os.path.exists(vm):
    t = open(vm, encoding='utf-8').read()
    old = '#define MODULE_VERMAGIC_MODVERSIONS ""'
    if old in t:
        t = t.replace(old, '#define MODULE_VERMAGIC_MODVERSIONS "modversions "', 1)
        open(vm, 'w', encoding='utf-8', newline='\n').write(t)
        report.append('vermagic.h: 强制输出 "modversions "')
    elif '#define MODULE_VERMAGIC_MODVERSIONS "modversions "' in t:
        report.append('vermagic.h: 已是 "modversions "')
    else:
        die('vermagic.h 结构不符，找不到 MODULE_VERMAGIC_MODVERSIONS 定义')
else:
    die('include/linux/vermagic.h 不存在')

    # 注意：这里【不能】把 KSU_MANUAL_HOOK 关掉。
    # 关掉后虽然 sucompat.c 能编过，但 setup.sh 给 fs/exec.c、fs/read_write.c、
    # drivers/input/input.c 打的调用点仍然引用 ksu_execveat_hook / ksu_vfs_read_hook /
    # ksu_input_hook，而这三个符号只在 manual-hook 的 glue 里定义 =>
    # vmlinux 链接失败（实测 run 47312955959）：
    #   fs/exec.c:1954: undefined reference to `ksu_execveat_hook'
    #   fs/read_write.c:598: undefined reference to `ksu_vfs_read_hook'
    #   drivers/input/input.c:458: undefined reference to `ksu_input_hook'
    # 真正的修法是保留 MANUAL_HOOK，改在 build.sh 里调 ci_fix_sucompat.py
    # 给 sucompat.c 补一个空的 su_kps[] 数组（见该脚本注释）。

lines = s.split('\n')
out = []
skip = False
nskip = 0
for ln in lines:
    st = ln.strip()
    if st.startswith('echo') and 'Building for AOSP' in st:
        skip = True
    if skip:
        out.append('#' + ln)
        nskip += 1
        if 'End of Building for AOSP' in ln:
            skip = False
        continue
    out.append(ln)

if nskip < 20:
    die('AOSP block markers not found (commented %d lines)' % nskip)
report.append('AOSP block commented: %d lines' % nskip)
s = '\n'.join(out)

# 3b) 在 setup.sh 注入完 KernelSU 之后立刻修 sucompat.c
#     （注入前该文件还不存在，所以只能挂在 build.sh 里跑）
if os.environ.get('SUS_SU_FLAG', '').strip().lower() in ('1', 'true', 'yes'):
    m = re.search(r'^([ \t]*)(?:curl -LSs "[^"]*SukiSU-Ultra[^"]*kernel/setup\.sh".*|sh \./suki_setup\.sh .*)$', s, re.M)
    if not m:
        die('setup.sh invocation line not found in build.sh')
    ind = m.group(1)
    s = (s[:m.end()] + '\n' + ind + 'python3 ci_fix_sucompat.py' + s[m.end():])
    report.append('ci_fix_sucompat.py hooked right after setup.sh')

# 4) kill the date/hash localversion rewrite
SED_OLD = 'sed -i "s/${local_version_str}/${local_version_date_str}/g"'
if SED_OLD not in s:
    die('localversion sed line not found in build.sh')
s = s.replace(SED_OLD, '# [ci_patch] disabled -> ' + SED_OLD)
report.append('date/hash localversion sed disabled')

open(p, 'w', encoding='utf-8', newline='\n').write(s)

# re-verify SUS_PATH is still live after all edits
live = [l.strip() for l in s.split('\n')
        if 'KSU_SUSFS_SUS_PATH' in l and not l.strip().startswith('#')]
if not live:
    die('no live SUS_PATH config line after patching')
report.append('live SUS_PATH lines: %d' % len(live))
for l in live:
    report.append('   ' + l)

# --------------------------------------------------------------- defconfig --
dc = 'arch/arm64/configs/%s_defconfig' % DEV
if not os.path.exists(dc):
    die('defconfig not found: ' + dc)
d = open(dc, encoding='utf-8').read()
d2, n = re.subn(r'^CONFIG_LOCALVERSION=.*$',
                'CONFIG_LOCALVERSION="%s"' % STOCK_LOCAL_VERSION,
                d, flags=re.M)
if n != 1:
    die('CONFIG_LOCALVERSION occurrences in %s: %d' % (dc, n))
open(dc, 'w', encoding='utf-8', newline='\n').write(d2)
report.append('%s CONFIG_LOCALVERSION="%s"' % (dc, STOCK_LOCAL_VERSION))

# ---------------------------------------------------------------- Makefile --
mk = open('Makefile', encoding='utf-8').read()
mk2, n = re.subn(r'^SUBLEVEL = \d+$', 'SUBLEVEL = ' + STOCK_SUBLEVEL, mk, flags=re.M)
if n != 1:
    die('SUBLEVEL occurrences in Makefile: %d' % n)
open('Makefile', 'w', encoding='utf-8', newline='\n').write(mk2)
report.append('Makefile SUBLEVEL = %s' % STOCK_SUBLEVEL)

# -------------------------------------------------------- setlocalversion ---
slv = 'scripts/setlocalversion'
if not os.path.exists(slv):
    die('scripts/setlocalversion not found')
# The upstream script prints $(localversion) itself: CONFIG_LOCALVERSION plus
# the git describe suffix plus a '+' when the tree is dirty. We keep the first
# part and drop the other two, otherwise the release string loses '-perf-...'.
open(slv, 'w', encoding='utf-8', newline='\n').write(
    '#!/bin/sh\n'
    '# [ci_patch] keep CONFIG_LOCALVERSION, drop git suffix and dirty marker\n'
    'if test -e include/config/auto.conf; then\n'
    '    . include/config/auto.conf\n'
    'fi\n'
    'if [ -z "$CONFIG_LOCALVERSION" ]; then\n'
    '    CONFIG_LOCALVERSION="%s"\n'
    'fi\n'
    'printf "%%s" "$CONFIG_LOCALVERSION"\n'
    'exit 0\n' % STOCK_LOCAL_VERSION)
os.chmod(slv, 0o755)
report.append('scripts/setlocalversion -> echo CONFIG_LOCALVERSION only')

# ------------------------------------------------------------ mkcompile_h ---
# Linux bakes this into /proc/version:
#   "Linux version " UTS_RELEASE " (" BY "@" HOST ") (" LINUX_COMPILER ") " UTS_VERSION
# BY/HOST come from KBUILD_BUILD_USER / KBUILD_BUILD_HOST (already set in the
# workflow). LINUX_COMPILER is the last line of `$CC -v`, which would spell out
# "Proton clang version 13.0.0" -- a well known third-party kernel toolchain.
# Replace it with a stock AOSP clang string so the banner looks like an
# ordinary Android 13 build.
mkh = 'scripts/mkcompile_h'
if not os.path.exists(mkh):
    die('scripts/mkcompile_h not found')
h = open(mkh, encoding='utf-8').read()

OLD_CC = '''  printf '#define LINUX_COMPILER "%s"\\n' "$CC_VERSION, $LD_VERSION"'''
NEW_CC = '''  if [ -n "$KBUILD_FAKE_COMPILER" ]; then
    printf '#define LINUX_COMPILER "%s"\\n' "$KBUILD_FAKE_COMPILER"
  else
    printf '#define LINUX_COMPILER "%s"\\n' "$CC_VERSION, $LD_VERSION"
  fi'''
if OLD_CC not in h:
    die('LINUX_COMPILER printf line not found in mkcompile_h')
h = h.replace(OLD_CC, NEW_CC)
open(mkh, 'w', encoding='utf-8', newline='\n').write(h)
report.append('mkcompile_h: LINUX_COMPILER override hook installed')

print('\n'.join(report))
print('target release string: 4.19.%s%s' % (STOCK_SUBLEVEL, STOCK_LOCAL_VERSION))
print('PATCH OK')
