import os
import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from google import genai
from supabase import create_client

# Kết nối Gemini và Supabase từ biến môi trường bảo mật
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

# 5 chuyên mục và từ khóa săn tin tương ứng
TOPICS = {
    "dai-hoc": "tuyển sinh điểm chuẩn Đại học Cần Thơ An Giang D01",
    "gia-xe": "giá xe máy ô tô mới nhất Việt Nam",
    "game-moi": "tin tức game mới phát hành PC console",
    "game-engine": "Unity Godot Unreal Engine cập nhật mới",
    "tutorial": "hướng dẫn lập trình làm game cho người mới"
}

def fetch_google_news(query):
    encoded_q = urllib.parse.quote(query)
    url = f"https://google.com{encoded_q}&hl=vi&gl=VN&ceid=VN:vi"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req) as response:
        xml_data = response.read()
    root = ET.fromstring(xml_data)
    items = []
    for item in root.findall('./channel/item')[:3]: # Lấy 3 tin mới nhất mỗi lần quét
        items.append({
            "title": item.find('title').text,
            "url": item.find('link').text
        })
    return items

def process_and_save(category, title, url):
    # Kiểm tra xem link bài viết đã tồn tại chưa
    existing = supabase.table("articles").select("id").eq("url", url).execute()
    if existing.data:
        return

    prompt = f"""
    Bạn là trợ lý biên tập tin tức thông minh. Hãy phân tích tiêu đề bài báo sau: "{title}"
    Trả về DUY NHẤT một chuỗi JSON hợp lệ (không bọc trong markdown) gồm các trường:
    - "summary": Tóm tắt ngắn gọn nội dung dự đoán và ý nghĩa của tin này bằng tiếng Việt (khoảng 2-3 câu).
    - "ai_score": Chấm điểm độ hữu ích và mới mẻ từ 1 đến 10 (số nguyên).
    - "quiz_question": Tạo 1 câu hỏi trắc nghiệm kiểm tra kiến thức từ tin này.
    - "quiz_options": Mảng gồm 4 đáp án ngắn gọn ["Đáp án A", "Đáp án B", "Đáp án C", "Đáp án D"].
    - "quiz_answer": Vị trí đáp án đúng (0, 1, 2 hoặc 3).
    """
    
    response = client.models.generate_content(
        model='gemini-2.5-flash',
        contents=prompt,
    )
    
    try:
        clean_json = response.text.strip().removeprefix("```json").removesuffix("```").strip()
        data = json.loads(clean_json)
        
        # Lưu bài mới vào Supabase
        supabase.table("articles").insert({
            "category": category,
            "title": title,
            "summary": data["summary"],
            "url": url,
            "ai_score": data["ai_score"],
            "quiz_question": data["quiz_question"],
            "quiz_options": data["quiz_options"],
            "quiz_answer": data["quiz_answer"]
        }).execute()
        
        # Cơ chế "tự xóa bài cũ, giữ bài hay": Giữ tối đa 15 bài/chuyên mục
        all_articles = supabase.table("articles").select("id, ai_score, created_at").eq("category", category).order("ai_score", desc=True).order("created_at", desc=True).execute()
        if len(all_articles.data) > 15:
            # Xóa những bài nằm ngoài top 15 bài điểm cao & mới nhất
            for old_item in all_articles.data[15:]:
                supabase.table("articles").delete().eq("id", old_item["id"]).execute()
                
    except Exception as e:
        print(f"Lỗi xử lý bài {title}: {e}")

if __name__ == "__main__":
    for cat, query in TOPICS.items():
        news_list = fetch_google_news(query)
        for news in news_list:
            process_and_save(cat, news["title"], news["url"])
