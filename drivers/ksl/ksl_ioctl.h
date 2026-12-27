/* SPDX-License-Identifier: GPL-2.0 */
/*
 * ksl_ioctl.h —— 内核模块与用户态共享的 ABI
 *
 * 设计约束（与 ACE 检测面相关，改这里之前先读）：
 *  - 单个 ioctl 携带多段读取，降低 syscall 频次与时间分布特征
 *  - 结构体只用定长整数，内核/用户态 sizeof 必须一致（arm64 下天然一致）
 *  - 不定义任何"写"命令：模块能力边界 = 只读
 */
#ifndef _KSL_IOCTL_H
#define _KSL_IOCTL_H

#include <linux/types.h>
#include <linux/ioctl.h>

#define KSL_VER          3
#define KSL_MAX_ENTS     128     /* 单次 ioctl 最多段数 */
#define KSL_MAX_CHUNK    0x1000  /* 单段最大字节数，避免长时持 mmap_sem */

struct ksl_ent {
	__u64 addr;   /* in : 目标进程虚拟地址 */
	__u64 out;    /* in : 本进程用户缓冲区 */
	__u32 size;   /* in : 期望字节数 */
	__u32 got;    /* out: 实际读到字节数，0 表示不可读/未映射 */
};

struct ksl_readv {
	__u32 pid;    /* in : 目标 tgid */
	__u32 cnt;    /* in : 段数 */
	__u64 ents;   /* in : struct ksl_ent 数组的用户态地址 */
};

struct ksl_info {
	__u32 abi;    /* out: KSL_VER */
	__u32 page;   /* out: PAGE_SIZE */
	__u64 ticks;  /* out: jiffies，纯作存活信号 */
};

#define KSL_IOC_READV  _IOWR('k', 1, struct ksl_readv)
#define KSL_IOC_INFO   _IOR('k', 2, struct ksl_info)

#endif /* _KSL_IOCTL_H */
