import re
import xml.etree.ElementTree as ET


def optimize_plc_code(raw_xml: str, block_name: str = "UnknownBlock", fold_structs: bool = False) -> str:
    clean_xml = re.sub(r'\sxmlns(:\w+)?="[^"]+"', '', raw_xml)

    try:
        root = ET.fromstring(clean_xml)
    except Exception as e:
        return f"/* XML 解析失败: {str(e)} */\n{raw_xml[:1000]}..."

    scl_lines = []
    block_type = "UNKNOWN"

    if root.find('.//SW.Blocks.GlobalDB') is not None:
        block_type = "DATA_BLOCK"
    elif root.find('.//SW.Blocks.FC') is not None:
        block_type = "FUNCTION"
    elif root.find('.//SW.Blocks.FB') is not None:
        block_type = "FUNCTION_BLOCK"
    elif root.find('.//SW.Types.UDT') is not None:
        block_type = "TYPE"
        fold_structs = False

    scl_lines.append(f"{block_type} \"{block_name}\"")

    def parse_members(parent_elem, indent="    ", depth=0):
        lines = []
        for member in parent_elem.findall('Member'):
            name = member.get('Name', 'Unknown')
            datatype = member.get('Datatype', 'Unknown')

            comment = ""
            comment_elem = member.find('.//Comment/MultiLanguageText')
            if comment_elem is not None and comment_elem.text:
                comment = f"   // {comment_elem.text.strip()}"

            start_val = ""
            start_val_elem = member.find('StartValue')
            if start_val_elem is not None and start_val_elem.text:
                start_val = f" := {start_val_elem.text}"

            if datatype.upper() == 'STRUCT':
                if fold_structs and depth >= 1:
                    lines.append(f"{indent}{name} : Struct; /* 📁 内联变量已折叠 */")
                else:
                    lines.append(f"{indent}{name} : Struct{comment}")
                    lines.extend(parse_members(member, indent + "    ", depth + 1))
                    lines.append(f"{indent}END_STRUCT;")
            else:
                lines.append(f"{indent}{name} : {datatype}{start_val};{comment}")
        return lines

    interface = root.find('.//Interface')
    if interface is not None:
        for section in interface.findall('Sections/Section'):
            sec_name = section.get('Name', 'VAR')
            scl_lines.append(f"   VAR_{sec_name.upper()}")
            scl_lines.extend(parse_members(section, "      ", 0))
            scl_lines.append(f"   END_VAR\n")

    if block_type == "DATA_BLOCK":
        scl_lines.append("BEGIN\nEND_DATA_BLOCK")
        return "\n".join(scl_lines)

    scl_lines.append("BEGIN")
    logic_found = False

    def detokenize_scl(node):
        scl_str = ""
        for elem in node.iter():
            tag = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
            if tag == 'Blank':
                scl_str += ' ' * int(elem.get('Num', '1'))
            elif tag == 'NewLine':
                scl_str += '\n' * int(elem.get('Num', '1'))
            elif tag == 'Token':
                text = elem.get('Text', '')
                if text in ['<', '>', '<=', '>=', '=', '<>', ':=', '+', '-', '*', '/']:
                    scl_str += f" {text} "
                else:
                    scl_str += text
            elif tag == 'Component':
                name = elem.get('Name', '')
                if name:
                    scl_str += f'"{name}"'
            elif tag == 'StringConstant':
                val = elem.get('Value') or elem.text or ''
                scl_str += f"'{val}'"
            elif tag == 'MultiLanguageText':
                if elem.text:
                    scl_str += f"/* {elem.text} */"
            elif tag in ['Instruction', 'CallInfo', 'TemplateValue', 'Pin', 'Access']:
                if 'Name' in elem.attrib:
                    scl_str += str(elem.get('Name'))
            elif tag in ['ConstantValue', 'Text', 'Value']:
                if elem.text and elem.text.strip():
                    scl_str += elem.text.strip()
            elif 'Value' in elem.attrib and tag in ['Constant', 'TypedConstant', 'Member']:
                scl_str += str(elem.get('Value'))
            elif 'StringValue' in elem.attrib:
                scl_str += f"'{elem.get('StringValue')}'"
        return scl_str

    networks = root.findall('.//SW.Blocks.CompileUnit')
    if networks:
        for i, net in enumerate(networks):
            net_text = ""
            st_nodes = net.findall('.//StructuredText')
            for st in st_nodes:
                net_text += detokenize_scl(st) + "\n"
            flg_nodes = net.findall('.//FlgNet')
            if flg_nodes:
                net_text += "\n   /* 🤖 梯形图(LAD)指令序列：\n"
                for elem in net.iter():
                    tag = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
                    if tag == 'Part':
                        net_text += f"      ▶ [指令]: {elem.get('Name', 'Unknown')}\n"
                    elif tag == 'Component':
                        net_text += f"         - (变量): {elem.get('Name', 'Unknown')}\n"
                    elif tag.endswith('Constant'):
                        net_text += f"         - (常数): {elem.get('Value', elem.text)}\n"
                net_text += "   */\n"
            if net_text.strip():
                scl_lines.append(f"\n   // ================= Network {i+1} =================")
                title = net.find('.//Title/MultiLanguageText')
                if title is not None and title.text:
                    scl_lines.append(f"   // 标题: {title.text}")
                scl_lines.append(net_text.rstrip())
                logic_found = True
    else:
        st_nodes = root.findall('.//StructuredText')
        for st in st_nodes:
            scl_lines.append(detokenize_scl(st))
            logic_found = True

    if not logic_found:
        scl_lines.append("   /* [未发现逻辑代码或被加密保护] */")

    if block_type == "FUNCTION":
        scl_lines.append("END_FUNCTION")
    elif block_type == "FUNCTION_BLOCK":
        scl_lines.append("END_FUNCTION_BLOCK")
    elif block_type == "TYPE":
        scl_lines.append("END_TYPE")

    return "\n".join(scl_lines)
