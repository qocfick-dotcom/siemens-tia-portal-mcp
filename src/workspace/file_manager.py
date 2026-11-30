import os
import json
import re
import logging

logger = logging.getLogger(__name__)

class FileManager:
    def __init__(self):
        pass

    def parse_ai_actions(self, ai_response_text: str) -> list:
        """
        容错解析器：从 AI 的大段回复中，精准提取 JSON 格式的文件修改动作
        """
        # 利用正则表达式提取 markdwon 里的 JSON 代码块
        json_pattern = re.compile(r'```json\s+(.*?)\s+```', re.DOTALL)
        matches = json_pattern.findall(ai_response_text)
        
        actions = []
        if matches:
            try:
                # 提取出 JSON 字符串并解析
                json_str = matches[-1] # 取最后一段 JSON，以防 AI 胡乱输出多段
                actions = json.loads(json_str)
                logger.debug(f"[+] 成功解析到 {len(actions)} 个文件修改动作。")
            except json.JSONDecodeError as e:
                logger.error(f"[!] AI 输出的 JSON 格式有误: {e}")
        else:
            logger.warning("[-] 没有在 AI 回复中检测到可执行的 JSON 修改指令。")
            
        return actions

    def execute_modifications(self, actions: list) -> bool:
        """
        根据动作列表，执行绝对路径文件的物理修改
        """
        if not actions:
            return False
            
        success = True
        for action in actions:
            action_type = action.get("action")
            # 【绝对规则】严格使用 AI 提供给我们的文件绝对路径
            file_abs_path = action.get("file_absolute_path")
            new_content = action.get("new_content")
            
            if action_type == "modify" and file_abs_path and new_content:
                # 再次校验绝对路径的合法性
                if not os.path.isabs(file_abs_path):
                    logger.error(f"[!] 安全拦截：AI 返还了非绝对路径 {file_abs_path}")
                    success = False
                    continue
                    
                # 写入文件
                try:
                    # 如果文件夹不存在（比如AI决定新建一个块），则自动创建
                    os.makedirs(os.path.dirname(file_abs_path), exist_ok=True)
                    
                    with open(file_abs_path, 'w', encoding='utf-8') as f:
                        f.write(new_content)
                    logger.info(f"[🚀 执行操作] 成功修改/创建文件 -> {file_abs_path}")
                except Exception as e:
                    logger.error(f"[!] 写入文件失败 {file_abs_path}: {e}")
                    success = False
            else:
                logger.warning(f"[-] 忽略无效的动作指令: {action}")
                
        return success