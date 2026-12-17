#!/usr/bin/env python3
"""
print_student_papers.py
检测本地网络打印机（优先匹配 7180），提交“学生练习版”进行 A4 纸双面长边翻转（Duplex）打印。
"""

import os
import sys
import glob
import subprocess

def get_target_printer(preferred_hint="7180"):
    # Run lpstat -p -d
    res = subprocess.run(["lpstat", "-p", "-d"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out = res.stdout
    
    printer_name = None
    default_printer = None
    
    for line in out.splitlines():
        if "printer" in line.lower() or "打印机" in line:
            # e.g. "printer Brother_DCP_7180DN is idle..." or "打印机Brother_DCP_7180DN闲置..."
            parts = line.replace("打印机", "printer ").split()
            if len(parts) >= 2:
                p = parts[1]
                if preferred_hint.lower() in p.lower():
                    printer_name = p
                    break
        if "default" in line.lower() or "默认" in line:
            parts = line.split(":")
            if len(parts) >= 2:
                default_printer = parts[1].strip()

    if printer_name:
        return printer_name
    if default_printer:
        return default_printer
    return "Brother_DCP_7180DN"

def print_student_pdfs(pdf_dir, printer=None):
    if not printer:
        printer = get_target_printer()

    pattern = os.path.join(pdf_dir, "*学生*.pdf")
    files = sorted(glob.glob(pattern))
    if not files:
        # fallback to any pdf in the directory
        files = sorted(glob.glob(os.path.join(pdf_dir, "*.pdf")))
        files = [f for f in files if "教师" not in f and "解析" not in f]

    if not files:
        print(f"❌ 在 {pdf_dir} 中未找到待打印的学生练习版 PDF。")
        return False

    print(f"🖨️ 目标打印机: {printer}")
    print(f"📄 找到 {len(files)} 份学生练习版 PDF，准备双面打印（A4）：\n")

    success_count = 0
    for f in files:
        fname = os.path.basename(f)
        cmd = [
            "lp",
            "-d", printer,
            "-o", "media=A4",
            "-o", "PageSize=A4",
            "-o", "sides=two-sided-long-edge",
            "-o", "Duplex=DuplexNoTumble",
            f
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            job_info = res.stdout.strip()
            print(f"✅ 已提交: {fname} -> {job_info}")
            success_count += 1
        else:
            print(f"❌ 提交失败: {fname} -> {res.stderr.strip()}")

    print(f"\n🎉 成功提交 {success_count} / {len(files)} 个双面打印任务！")
    return success_count == len(files)

if __name__ == "__main__":
    target_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    custom_printer = sys.argv[2] if len(sys.argv) > 2 else None
    print_student_pdfs(os.path.abspath(target_dir), custom_printer)

