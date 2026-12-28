// SPDX-License-Identifier: GPL-2.0
/*
 * ksl —— 只读跨进程内存访问器，built-in（kernel 4.19 / arm64 / non-GKI）
 *
 * 为什么必须在内核：
 *   ACE(libtersafe/libtprt) 的用户态检测面是
 *     1) /proc/self/status 的 TracerPid  (ptrace attach 会暴露)
 *     2) maps 里出现异常 .so / memfd 映射（注入会暴露）
 *     3) 自身代码段 CRC、dlsym/GOT 表、inline hook 前几字节
 *     4) 对 /proc/self/mem 的 open 与读写 syscall 序列
 *   本模块只读目标进程内存：
 *     - 主路径调用 access_process_vm()
 *     - 目标 VMA 只有写权限（如 FNamePool 所在的 .bss）时，用
 *       get_user_pages_remote(FOLL_FORCE) 按页只读回退；
 *     - 不 attach、不产生 TracerPid，不打开 /proc/<pid>/mem
 *     - 不往目标进程写任何字节、不建映射
 *     - 不碰目标代码段，不触发任何 CRC 变化
 *   → 上述 1~4 全部不触发。
 *
 * 隐藏面（模块自身的可见性）：
 *   - built-in 后不再有 /proc/modules、/sys/module 的模块记录；
 *   - 不导出符号、不注册 proc/sysfs 节点；
 *   - 用 cdev_add 而不是 register_chrdev：后者会把 "240 ksl" 写进
 *     /proc/devices（0444，普通 app 就能读），前者只挂 cdev_map，
 *     open() 照常由 chrdev_open → kobj_lookup 解析，但 /proc/devices 干净；
 *   - 函数/对象使用通用名称，避免在 kallsyms 中出现显眼的 ksl 标识；
 *   - 设备节点不落在 /dev，由用户态 daemon 以 240:0 打开后立即 unlink。
 */

#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/init.h>
#include <linux/fs.h>
#include <linux/uaccess.h>
#include <linux/slab.h>
#include <linux/pid.h>
#include <linux/sched.h>
#include <linux/sched/mm.h>
#include <linux/sched/task.h>
#include <linux/mm.h>
#include <linux/capability.h>
#include <linux/kobject.h>
#include <linux/cdev.h>
#include <linux/kdev_t.h>
#include <linux/jiffies.h>
#include <linux/highmem.h>

#include "ksl_ioctl.h"

#define AUX_MAJOR	240

/* ---------------- 打开权限：只给真正有 root 语义的进程 ---------------- */
static int aux_open(struct inode *inode, struct file *file)
{
	if (!capable(CAP_SYS_ADMIN) || !capable(CAP_SYS_PTRACE))
		return -EPERM;
	return 0;
}

static int aux_release(struct inode *inode, struct file *file)
{
	return 0;
}

/*
 * access_process_vm() 对去掉 VM_READ 的 VMA（例如 FNamePool 所在的只写
 * .bss）返回 0。此时用 get_user_pages_remote(FOLL_FORCE) 按页读取：
 *   - 不设置 FOLL_WRITE，只读页面内容；
 *   - 不打开 /proc/<pid>/mem，不触发目标进程的 inotify 事件；
 *   - 仅对 access_process_vm() 没有读完的部分调用。
 */
static int aux_read_gup(struct task_struct *task, struct mm_struct *mm,
			unsigned long addr, void *buf, unsigned int len)
{
	unsigned int done = 0;

	down_read(&mm->mmap_sem);
	while (done < len) {
		struct page *page = NULL;
		unsigned long va = addr + done;
		unsigned int off = va & (PAGE_SIZE - 1);
		unsigned int part = min_t(unsigned int, len - done,
					  PAGE_SIZE - off);
		long n;
		void *kaddr;

		n = get_user_pages_remote(task, mm, va & PAGE_MASK, 1,
					  FOLL_FORCE, &page, NULL, NULL);
		if (n != 1)
			break;

		kaddr = kmap(page);
		memcpy((char *)buf + done, (char *)kaddr + off, part);
		kunmap(page);
		put_page(page);
		done += part;
	}
	up_read(&mm->mmap_sem);

	return done;
}

/* ---------------- 核心：批量只读 ---------------- */
static long aux_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct ksl_readv rq;
	struct ksl_ent *ents = NULL;
	struct pid *pid = NULL;
	struct task_struct *task = NULL;
	struct mm_struct *mm = NULL;
	void *kbuf = NULL;
	long ret = 0;
	u32 i;

	switch (cmd) {
	case KSL_IOC_INFO: {
		struct ksl_info info;

		memset(&info, 0, sizeof(info));
		info.abi = KSL_VER;
		info.page = PAGE_SIZE;
		info.ticks = (u64)jiffies;
		if (copy_to_user((void __user *)arg, &info, sizeof(info)))
			return -EFAULT;
		return 0;
	}
	case KSL_IOC_READV:
		break;
	default:
		return -ENOTTY;
	}

	if (copy_from_user(&rq, (void __user *)arg, sizeof(rq)))
		return -EFAULT;

	if (rq.cnt == 0 || rq.cnt > KSL_MAX_ENTS)
		return -EINVAL;

	ents = kcalloc(rq.cnt, sizeof(*ents), GFP_KERNEL);
	if (!ents)
		return -ENOMEM;

	if (copy_from_user(ents, (void __user *)(unsigned long)rq.ents,
			   rq.cnt * sizeof(*ents))) {
		ret = -EFAULT;
		goto out_free;
	}

	pid = find_get_pid((pid_t)rq.pid);
	if (!pid) {
		ret = -ESRCH;
		goto out_free;
	}
	task = get_pid_task(pid, PIDTYPE_PID);
	put_pid(pid);
	pid = NULL;
	if (!task) {
		ret = -ESRCH;
		goto out_free;
	}

	mm = get_task_mm(task);
	if (!mm) {
		ret = -EINVAL;
		goto out_task;
	}

	kbuf = kmalloc(KSL_MAX_CHUNK, GFP_KERNEL);
	if (!kbuf) {
		ret = -ENOMEM;
		goto out_mm;
	}

	for (i = 0; i < rq.cnt; i++) {
		struct ksl_ent *e = &ents[i];
		u32 want = e->size;
		int n;

		e->got = 0;
		if (want == 0)
			continue;
		if (want > KSL_MAX_CHUNK)
			want = KSL_MAX_CHUNK;

		n = access_process_vm(task, (unsigned long)e->addr, kbuf, want, 0);
		if (n < 0)
			n = 0;
		if ((u32)n < want) {
			int more = aux_read_gup(task, mm,
						(unsigned long)e->addr + n,
						(char *)kbuf + n,
						want - (u32)n);
			if (more > 0)
				n += more;
		}
		if (n <= 0)
			continue;

		if (copy_to_user((void __user *)(unsigned long)e->out, kbuf, n)) {
			e->got = 0;
			ret = -EFAULT;
			break;
		}
		e->got = (u32)n;
	}

	/* 回写每段的 got，让用户态知道哪些地址真的可读 */
	if (copy_to_user((void __user *)(unsigned long)rq.ents, ents,
			 rq.cnt * sizeof(*ents)) && ret == 0)
		ret = -EFAULT;

	kfree(kbuf);
out_mm:
	mmput(mm);
out_task:
	put_task_struct(task);
out_free:
	kfree(ents);
	return ret;
}

static const struct file_operations aux_fops = {
	.open		= aux_open,
	.release	= aux_release,
	.unlocked_ioctl	= aux_ioctl,
};

/*
 * 静态 cdev 而不是 register_chrdev：
 *   register_chrdev() 会在 chrdevs[] 里占一个槽，/proc/devices 会打印
 *   "240 ksl" —— 那是个 0444 文件，普通 app 读得到，等于自报家门。
 *   cdev_add() 只进 cdev_map，chrdev_open() 通过 kobj_lookup(cdev_map, ...)
 *   解析 inode->i_rdev，所以 mknod 出来的节点照样能 open，只是不再
 *   出现在 /proc/devices 里。
 *
 * 代价：240 这个主设备号没有在 chrdevs[] 里登记，理论上可被别的模块
 * 抢占。本机上 240 空闲，且用户态按 240:0 打开，不按名字找设备。
 */
static struct cdev aux_cdev;

static int __init aux_init(void)
{
	int ret;
	dev_t dev = MKDEV(AUX_MAJOR, 0);

	cdev_init(&aux_cdev, &aux_fops);

	ret = cdev_add(&aux_cdev, dev, 1);
	if (ret < 0)
		return ret;

	return 0;
}

/*
 * 不提供 __exit：built-in 驱动无卸载路径，同时避免 rmmod 路径上的
 * use-after-free。
 */
device_initcall(aux_init);
