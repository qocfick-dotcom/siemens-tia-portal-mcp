# src/agent/context_builder.py
import os
import xml.etree.ElementTree as ET
import logging
import re

logger = logging.getLogger(__name__)


class ContextBuilder:
    def __init__(self, workspace_dir: str):
        self.workspace_dir = workspace_dir

    def _detect_block_type(self, raw_xml: str) -> str:
        text = str(raw_xml or "")
        if "SW.Types.UDT" in text:
            return "UDT"
        if "SW.Blocks.GlobalDB" in text:
            return "GlobalDB"
        if "SW.Blocks.InstanceDB" in text:
            return "InstanceDB"
        if "SW.Blocks.OB" in text:
            return "OB"
        if "SW.Blocks.FC" in text:
            return "FC"
        if "SW.Blocks.FB" in text:
            return "FB"
        return "UNKNOWN"

    def _build_plc_directory_mapping(self):
        """构建 PLC 目录级块名映射：文件夹 -> 块名列表"""
        plc_root = os.path.join(self.workspace_dir, "PLC")
        if not os.path.exists(plc_root):
            return "## 0. PLC 目录级块名映射 (Folder -> Blocks)\n⚠️ 未发现 PLC 导出目录。\n", []

        folder_to_blocks = {}
        flat_index = []

        for root, _, files in os.walk(plc_root):
            xml_files = [f for f in files if f.endswith('.xml')]
            if not xml_files:
                continue

            rel_folder = os.path.relpath(root, plc_root).replace('\\', '/')
            if rel_folder == '.':
                rel_folder = '(PLC根目录)'

            folder_to_blocks.setdefault(rel_folder, [])

            for file in sorted(xml_files):
                path = os.path.join(root, file)
                block_name = os.path.basename(path).replace('.xml', '')
                block_type = "UNKNOWN"
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        raw_xml = f.read()
                    block_type = self._detect_block_type(raw_xml)
                except Exception:
                    pass

                folder_to_blocks[rel_folder].append((block_name, block_type))
                flat_index.append({
                    "name": block_name,
                    "type": block_type,
                    "folder": rel_folder,
                    "path": f"PLC/{rel_folder}/{file}" if rel_folder != '(PLC根目录)' else f"PLC/{file}",
                })

        lines = ["## 0. PLC 目录级块名映射 (Folder -> Blocks)"]
        if not folder_to_blocks:
            lines.append("无 PLC 块映射。")
            return "\n".join(lines) + "\n", flat_index

        for folder in sorted(folder_to_blocks.keys()):
            lines.append(f"\n### 📁 {folder}")
            for name, btype in sorted(folder_to_blocks[folder], key=lambda x: x[0].lower()):
                lines.append(f"- [{btype}] {name}")

        lines.append("\n### 🔎 块名快速索引")
        for item in sorted(flat_index, key=lambda x: x["name"].lower()):
            lines.append(f"- {item['name']} | {item['type']} | {item['folder']}")

        return "\n".join(lines) + "\n", flat_index

    def _parse_xml_interface(self, filepath: str) -> str:
        """解析单个 XML 文件，提取其数据结构和接口定义"""
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                raw_xml = f.read()

            clean_xml = re.sub(r'\sxmlns="[^"]+"', '', raw_xml, count=1)
            root = ET.fromstring(clean_xml)

            block_type = "UNKNOWN"
            if root.find('.//SW.Blocks.GlobalDB') is not None:
                block_type = "GlobalDB"
            elif root.find('.//SW.Blocks.FC') is not None:
                block_type = "FC"
            elif root.find('.//SW.Blocks.FB') is not None:
                block_type = "FB"
            elif root.find('.//SW.Types.UDT') is not None:
                block_type = "UDT"

            interface_elem = root.find('.//Interface')
            if interface_elem is None:
                return ""

            lines = []

            def parse_members(parent_elem, indent=""):
                for member in parent_elem.findall('Member'):
                    name = member.get('Name', 'Unknown')
                    datatype = member.get('Datatype', 'Unknown')
                    comment = ""
                    comment_elem = member.find('.//Comment/MultiLanguageText')
                    if comment_elem is not None and comment_elem.text:
                        comment = f" // {comment_elem.text.strip()}"

                    if datatype.upper() == 'STRUCT':
                        lines.append(f"{indent}- {name} (Struct){comment}")
                        parse_members(member, indent + "  ")
                    else:
                        lines.append(f"{indent}- {name}: {datatype}{comment}")

            for section in interface_elem.findall('Sections/Section'):
                sec_name = section.get('Name', 'VAR')
                if block_type in ["FC", "FB"] and sec_name not in ["Input", "Output", "InOut"]:
                    continue

                members = section.findall('Member')
                if members:
                    lines.append(f"  [{sec_name}]")
                    parse_members(section, "    ")

            if not lines:
                return ""
            return f"🔹 {block_type}: {os.path.basename(filepath).replace('.xml', '')}\n" + "\n".join(lines) + "\n"

        except Exception as e:
            logger.error(f"[ContextBuilder] 解析 {filepath} 失败: {e}")
            return ""

    def build_global_memory(self):
        """扫描工作区，生成全局记忆文件 Global_Memory.md"""
        logger.info("[*] 开始生成全局上下文记忆...")
        memory_file = os.path.join(self.workspace_dir, "Global_Memory.md")

        folder_mapping_md, _ = self._build_plc_directory_mapping()
        udt_blocks = []
        db_blocks = []
        fc_fb_blocks = []

        for root, _, files in os.walk(self.workspace_dir):
            for file in files:
                if file.endswith('.xml'):
                    filepath = os.path.join(root, file)
                    interface_data = self._parse_xml_interface(filepath)
                    if not interface_data:
                        continue

                    if "🔹 UDT" in interface_data:
                        udt_blocks.append(interface_data)
                    elif "🔹 GlobalDB" in interface_data:
                        db_blocks.append(interface_data)
                    elif "🔹 FC" in interface_data or "🔹 FB" in interface_data:
                        fc_fb_blocks.append(interface_data)

        memory_content = "# 🧠 PLC 全局数据点位与接口记忆库 (Global Memory)\n"
        memory_content += "*(本文件包含当前 PLC 项目的目录级块映射、全局 UDT/DB 变量结构，以及 FC/FB 的调用接口。请优先按目录映射定位块名，再执行 read。)*\n\n"

        memory_content += folder_mapping_md
        memory_content += "\n## 1. 核心数据类型 (UDTs)\n"
        memory_content += "\n".join(udt_blocks) if udt_blocks else "无 UDT 定义。\n"
        memory_content += "\n## 2. 全局数据块 (Global DBs)\n"
        memory_content += "\n".join(db_blocks) if db_blocks else "无全局 DB 定义。\n"
        memory_content += "\n## 3. 逻辑块对外接口 (FC/FB IOs)\n"
        memory_content += "\n".join(fc_fb_blocks) if fc_fb_blocks else "无功能块接口。\n"

        hmi_context_file = os.path.join(self.workspace_dir, "HMI", "HMI_Context.md")
        if os.path.exists(hmi_context_file):
            try:
                with open(hmi_context_file, 'r', encoding='utf-8') as f:
                    memory_content += "\n\n" + f.read()
                logger.info("[+] 成功将 HMI 视图汇编入全局记忆库。")
            except Exception as e:
                logger.error(f"[!] 读取 HMI 摘要并入库失败: {e}")

        try:
            with open(memory_file, 'w', encoding='utf-8') as f:
                f.write(memory_content)
            logger.info(f"[+] 全局记忆生成成功: {memory_file}")
            return memory_content
        except Exception as e:
            logger.error(f"[!] 写入 Global_Memory.md 失败: {e}")
            return ""
