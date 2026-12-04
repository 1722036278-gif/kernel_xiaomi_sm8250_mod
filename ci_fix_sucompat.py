#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在 build.sh 里、setup.sh 注入完 KernelSU 之后运行。

问题：
  SukiSU 的 drivers/kernelsu/sucompat.c 中，
    static struct kprobe *su_kps[5];
  只在 #ifdef CONFIG_KSU_KPROBES_HOOK 块里声明；
  而 #ifdef CONFIG_KSU_SUSFS_SUS_SU 块里的 ksu_is_su_kps_enabled()
  无条件引用 su_kps：
    sucompat.c:412: error: use of undeclared identifier 'su_kps'
  => manual-hook 模式（本项目必须用，否则 ksu_execveat_hook 等符号链接失败）
     + SUS_SU 二者无法共存。

修法：
  不动编译开关，只在 manual-hook 模式下补一个全 NULL 的空数组。
  ksu_is_su_kps_enabled() 因而恒返回 false（= kprobes 未接管 su），
  正是 SUS_SU 需要的状态，后续 ksu_susfs 会自动走 sus_su 分支。
"""
import io
import os
import sys

P = 'drivers/kernelsu/sucompat.c'
MARK = 'ci_patch: ksu_is_su_kps_enabled'

if not os.path.exists(P):
    sys.exit('[ci] sucompat.c 不存在（setup.sh 没跑成？）: ' + P)

s = io.open(P, encoding='utf-8').read()
if MARK in s:
    print('[ci] sucompat.c 已经补过 su_kps，跳过')
    sys.exit(0)

anchor = '#ifdef CONFIG_KSU_KPROBES_HOOK\n\nstatic int faccessat_handler_pre'
if anchor not in s:
    sys.exit('[ci] 找不到 faccessat_handler_pre 前的 #ifdef 锚点，sucompat.c 结构变了')

decl = (
    '#if defined(CONFIG_KSU_SUSFS_SUS_SU) && !defined(CONFIG_KSU_KPROBES_HOOK)\n'
    '/* ' + MARK + '() 在 SUS_SU 下会引用 su_kps，\n'
    ' * 但该数组只在 CONFIG_KSU_KPROBES_HOOK 块里声明；\n'
    ' * manual-hook 模式下补一个全 NULL 的空数组，让 SUS_SU 能编过并正常启用。 */\n'
    'static struct kprobe *su_kps[5];\n'
    '#endif\n'
    '\n'
)

s = s.replace(anchor, decl + anchor, 1)
io.open(P, 'w', encoding='utf-8', newline='\n').write(s)
print('[ci] sucompat.c 已补 su_kps[]（manual-hook + SUS_SU 组合）')
