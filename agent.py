import os
import time
import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET

from google import genai
from google.genai import types
from supabase import create_client

client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options=types.HttpOptions(api_version="v1beta"),
)
supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

TOPICS = {
    "dai-hoc": "tuyển sinh điểm chuẩn Đại học Cần Thơ An Giang D01",
    "gia-xe": "giá xe máy ô tô mới nhất Việt Nam",
    "game-moi": "tin tức game mới phát hành PC console",
    "game-engine": "Unity Godot Unreal Engine cập nhật mới",
    "tutorial": "hướng dẫn lập trình làm game cho người mới",
}

MAX_PER_CATEGORY = 15
NEWS_PER_QUERY = 3

# Thử lần lượt từ model mới nhất đến model dự phòng ổn định
CANDIDATE_MODELS = [
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemini-2.5-flash",
]


def fetch_google_news(query):
    """Lấy tối đa NEWS_PER_QUERY bài từ Google News RSS."""
    params = urllib.parse.urlencode({
        "q": query,
        "hl": "vi",
        "gl": "VN",
        "ceid": "VN:vi",
    })
    # Lỗi cũ: "https://google.com?" không phải RSS, phải dùng endpoint RSS của Google News.
    url = "https://news.google.com/rss/search?" + params
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    })
    with urllib.request.urlopen(req, timeout=20) as response:
        xml_data = response.read()

    root = ET.fromstring(xml_data)
    items = []
    for item in root.findall("./channel/item")[:NEWS_PER_QUERY]:
        title = item.findtext("title")
        link = item.findtext("link")
        if title and link:
            items.append({"title": title.strip(), "url": link.strip()})
    return items


def build_config(model_name):
    """thinking_level chỉ hợp lệ với dòng Gemini 3; model khác thì bỏ qua."""
    kwargs = {"response_mime_type": "application/json"}
    if model_name.startswith("gemini-3"):
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="low")
    return types.GenerateContentConfig(**kwargs)


def ask_gemini_safely(prompt):
    """Thử lần lượt các model; trả về text của model đầu tiên thành công."""
    last_error = None
    for model_name in CANDIDATE_MODELS:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=build_config(model_name),
            )
            if response.text:
                return response.text
            last_error = ValueError(f"{model_name} trả về nội dung rỗng")
        except Exception as e:
            last_error = e
            print(f"  Model {model_name} lỗi: {e}")
    raise last_error


def parse_ai_response(text):
    """Làm sạch và kiểm tra dữ liệu AI trả về; ném lỗi nếu không hợp lệ."""
    clean = text.strip()
    clean = clean.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    data = json.loads(clean)

    options = data["quiz_options"]
    if not isinstance(options, list) or len(options) != 4:
        raise ValueError("quiz_options phải là mảng gồm 4 phần tử")

    answer = int(data["quiz_answer"])
    if answer not in (0, 1, 2, 3):
        raise ValueError("quiz_answer phải nằm trong 0..3")

    score = max(1, min(10, int(data["ai_score"])))

    return {
        "summary": str(data["summary"]).strip(),
        "ai_score": score,
        "quiz_question": str(data["quiz_question"]).strip(),
        "quiz_options": [str(o).strip() for o in options],
        "quiz_answer": answer,
    }


def prune_category(category):
    """Chỉ giữ MAX_PER_CATEGORY bài điểm cao nhất, mới nhất trong danh mục."""
    rows = (
        supabase.table("articles")
        .select("id")
        .eq("category", category)
        .order("ai_score", desc=True)
        .order("created_at", desc=True)
        .execute()
    )
    old_ids = [r["id"] for r in rows.data[MAX_PER_CATEGORY:]]
    if old_ids:
        supabase.table("articles").delete().in_("id", old_ids).execute()


def process_and_save(category, title, url):
    """Trả về True nếu đã gọi AI (để biết cần nghỉ tránh rate limit)."""
    existing = supabase.table("articles").select("id").eq("url", url).execute()
    if existing.data:
        return False

    prompt = f"""
Bạn là trợ lý biên tập tin tức thông minh. Hãy phân tích tiêu đề bài báo sau: "{title}"
Trả về DUY NHẤT một đối tượng JSON hợp lệ gồm các trường:
- "summary": Tóm tắt ngắn gọn nội dung dự đoán và ý nghĩa của tin này bằng tiếng Việt (khoảng 2-3 câu).
- "ai_score": Chấm điểm độ hữu ích và mới mẻ từ 1 đến 10 (số nguyên).
- "quiz_question": Tạo 1 câu hỏi trắc nghiệm kiểm tra kiến thức từ tin này.
- "quiz_options": Mảng gồm đúng 4 đáp án ngắn gọn.
- "quiz_answer": Vị trí đáp án đúng trong quiz_options (0, 1, 2 hoặc 3).
"""

    try:
        data = parse_ai_response(ask_gemini_safely(prompt))

        supabase.table("articles").insert({
            "category": category,
            "title": title,
            "summary": data["summary"],
            "url": url,
            "ai_score": data["ai_score"],
            "quiz_question": data["quiz_question"],
            "quiz_options": data["quiz_options"],
            "quiz_answer": data["quiz_answer"],
        }).execute()
        print(f"Đã lưu thành công: {title}")
    except Exception as e:
        print(f"Lỗi xử lý bài '{title}': {e}")
    return True


if __name__ == "__main__":
    for cat, query in TOPICS.items():
        try:
            news_list = fetch_google_news(query)
        except Exception as e:
            print(f"Lỗi lấy tin danh mục {cat}: {e}")
            continue

        for news in news_list:
            if process_and_save(cat, news["title"], news["url"]):
                time.sleep(2)  # chỉ nghỉ sau khi thực sự gọi AI

        try:
            prune_category(cat)  # dọn một lần mỗi danh mục
        except Exception as e:
            print(f"Lỗi dọn bài cũ danh mục {cat}: {e}")

        time.sleep(3)
