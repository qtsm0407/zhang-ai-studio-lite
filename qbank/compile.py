"""compile.py — XeLaTeX 编译与页数校验。

复制自 iCloud 备课/.agents/skills/math-exam-analysis/scripts/compile_and_verify.py（原件未改），并加了 compile_tex / page_count
供 render、report、bank export 调用。

    python3 -m qbank.compile <目录>    编译目录下全部 .tex，严格校验每份 PDF 整整 2 页，归档源码到 归档/，清理中间文件
"""
import glob, os, shutil, subprocess, sys

from qbank import bank as Q


def page_count(pdf_path):
    import pymupdf as fitz  # PyMuPDF official import; fitz compatibility layer may write stdout
    with fitz.open(pdf_path) as doc:
        return doc.page_count


def compile_tex(tex_path, timeout=180, *, env=None):
    """编译一个 .tex（在其所在目录）。返回 (页数, 错误行)；编译失败时页数为 None。"""
    engine = Q.xelatex()
    pdf = tex_path[:-4] + '.pdf'
    log_path = tex_path[:-4] + '.log'
    for path in (pdf, log_path):
        if os.path.exists(path):
            os.remove(path)
    try:
        r = subprocess.run([engine, '-no-shell-escape', '-interaction=nonstopmode', os.path.basename(tex_path)], cwd=os.path.dirname(tex_path),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace', timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        if os.path.exists(pdf):
            os.remove(pdf)
        return None, ['XeLaTeX 编译超时（%s 秒）' % timeout]
    log = r.stdout or ''
    if os.path.exists(log_path):
        with open(log_path, encoding='utf-8', errors='replace') as f:
            log += '\n' + f.read()
    errors = list(dict.fromkeys(l for l in log.splitlines() if l.startswith(('!', 'Missing character:'))))[:3]
    if errors or r.returncode or not os.path.exists(pdf):
        if os.path.exists(pdf):
            os.remove(pdf)
        return None, errors or ['XeLaTeX 返回码 %d，未生成有效 PDF' % r.returncode]
    return page_count(pdf), []


def process_directory(work_dir, pages_required=2):
    archive_dir = os.path.join(work_dir, "归档")
    os.makedirs(archive_dir, exist_ok=True)

    tex_files = sorted(glob.glob(os.path.join(work_dir, "*.tex")))
    if not tex_files:
        print(f"No .tex files found directly in {work_dir}.")
        return True

    print(f"Found {len(tex_files)} .tex files to compile in {work_dir}...")
    all_passed = True
    compiled_tex = []

    for tex_path in tex_files:
        fname = os.path.basename(tex_path)
        base = os.path.splitext(fname)[0]
        n, errors = compile_tex(tex_path)
        if n is None:
            print(f"❌ 编译失败: {fname}")
            print('\n'.join(errors))
            all_passed = False
            continue

        if n == pages_required:
            print(f"✅ 校验通过 (整整 {pages_required} 页): {base}.pdf")
            compiled_tex.append(tex_path)
        else:
            print(f"⚠️ 页数异常: {base}.pdf 共有 {n} 页 (必须严格为 {pages_required} 页)!")
            all_passed = False

    # 归档已通过编译的 .tex 文件
    for t in compiled_tex:
        dst = os.path.join(archive_dir, os.path.basename(t))
        shutil.move(t, dst)
        print(f"📦 已归档源码: {os.path.basename(t)} -> 归档/")

    # 清理所有中间缓存垃圾文件
    for ext in ["*.aux", "*.log", "*.out", "*.synctex.gz", "*.bbl", "*.blg"]:
        for garbage in glob.glob(os.path.join(work_dir, ext)):
            try:
                os.remove(garbage)
            except Exception:
                pass
    print("🧹 中间垃圾文件已清理完毕。")

    return all_passed


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    target_dir = argv[0] if argv else "."
    success = process_directory(os.path.abspath(target_dir))
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
