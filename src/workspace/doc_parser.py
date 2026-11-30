import os
import logging

logger = logging.getLogger(__name__)

def extract_text_from_file(file_path: str) -> str:
    """根据文件后缀，自动使用合适的工具提取文本内容"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.pdf':
            import fitz  # PyMuPDF
            doc = fitz.open(file_path)
            return "\n".join([page.get_text() for page in doc])
            
        elif ext == '.docx':
            import docx
            doc = docx.Document(file_path)
            return "\n".join([para.text for para in doc.paragraphs])
            
        elif ext in ['.xlsx', '.xls']:
            import pandas as pd
            # 限制只读取前 200 行，防止 Excel 太大撑爆 Token
            df = pd.read_excel(file_path, nrows=200) 
            return df.to_string()
            
        elif ext in ['.scl', '.xml', '.txt', '.md', '.py', '.json', '.yaml']:
            with open(file_path, 'r', encoding='utf-8') as f:
                return f.read()
        else:
            return f"[系统提示] 暂不支持直接解析 {ext} 格式的文件。"
    except Exception as e:
        logger.error(f"解析文件 {file_path} 失败: {str(e)}")
        raise Exception(f"文件解析失败: {str(e)}")