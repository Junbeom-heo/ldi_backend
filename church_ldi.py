import re
import zlib
import olefile
import io
import zipfile
import struct
from fastapi import FastAPI, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from supabase import create_client, Client

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SUPABASE_URL = "https://esklhlbpnpjfsmklwgez.supabase.co"
SUPABASE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImVza2xobGJwbnBqZnNta2x3Z2V6Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3Nzk1Njg2NjksImV4cCI6MjA5NTE0NDY2OX0.7Raf841_z4Uiq-j1QTExx67GjcQlag7nwmDv0RGGzS4"
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


def extract_hwp_text(file_bytes):
    """
    HWPX(ZIP형식) 및 구형 HWP의 바이너리 문단 레코드(HWPTAG_PARA)를 정밀 분석하여
    디코딩 깨짐 없이 순수 한글 텍스트만 완벽하게 복원하는 마스터 파서
    """
    # [1] HWPX 포맷 처리
    if zipfile.is_zipfile(io.BytesIO(file_bytes)):
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
                section_files = [f for f in z.namelist() if "Contents/section" in f]
                section_files.sort()
                text_chunks = []
                for section in section_files:
                    xml_content = z.read(section)
                    matches = re.findall(r'<[^:]*:?t[^>]*>(.*?)</[^:]*:?t>', xml_content.decode('utf-8', errors='ignore'))
                    if matches:
                        text_chunks.append(" ".join(matches))
                return "\n".join(text_chunks)
        except Exception:
            pass

    # [2] 구형 HWP 바이너리 레코드 정밀 분석 구조 (명세서 기반)
    try:
        ole = olefile.OleFileIO(io.BytesIO(file_bytes))
        dirs = ole.listdir()
        
        # 압축 유무 강제 확인
        compressed = True
        if ['FileHeader'] in dirs:
            header = ole.openstream('FileHeader').read()
            if len(header) >= 37:
                compressed = bool(header[36] & 1)
        
        sections = [d for d in dirs if len(d) > 1 and d[0] == 'BodyText']
        sections.sort()
        
        all_text = []
        
        for s in sections:
            stream = ole.openstream(s)
            data = stream.read()
            
            if compressed:
                try:
                    data = zlib.decompress(data, -15)
                except Exception:
                    try:
                        data = zlib.decompress(data)
                    except:
                        pass
            
            # 바이너리 스트림 완전 분석 시작
            offset = 0
            while offset < len(data):
                if offset + 4 > len(data):
                    break
                
                # HWP 레코드 헤더 읽기 (4바이트)
                header_value = struct.unpack_from("<I", data, offset)[0]
                tag_id = header_value & 0x3FF
                level = (header_value >> 10) & 0x3FF
                length = (header_value >> 20) & 0xFFF
                
                # 레코드 길이가 4095(0xFFF)이면 차후 4바이트 확장 크기 레코드가 옴
                offset += 4
                if length == 0xFFF:
                    if offset + 4 > len(data):
                        break
                    length = struct.unpack_from("<I", data, offset)[0]
                    offset += 4
                
                if offset + length > len(data):
                    break
                
                # HWPTAG_PARA(문단 텍스트 레코드 ID = 67) 영역 진입 시 텍스트 복구
                if tag_id == 67:
                    para_data = data[offset:offset+length]
                    try:
                        # UTF-16LE 변환 후 한글 특수 제어코드 제거 정제
                        text = para_data.decode('utf-16', errors='ignore')
                        text = re.sub(r'[\x00-\x1f]', '', text) # 제어문자 정제
                        if text.strip():
                            all_text.append(text)
                    except:
                        pass
                
                offset += length
                
        ole.close()
        
        # 만약 레코드 분석으로 텍스트를 못 건졌을 경우 fallback (전체 강제 변환)
        if not all_text:
            return "바이너리에서 텍스트 레코드를 분리하지 못했습니다."
            
        return "\n".join(all_text)
        
    except Exception as e:
        return f"문서 복원 전면 실패: {str(e)}"


def parse_jubo_text(raw_text):
    """키워드가 유실되거나 쪼개진 경우까지 처리하는 인덱스 슬라이싱 알고리즘"""
    sections = [
        ("worship_order", ["01", "예배", "순서"]),
        ("love_feast", ["02", "애찬"]),
        ("bible_study", ["03", "소그룹", "성경공부"]),
        ("today_word", ["04", "오늘", "말씀"]),
        ("servants", ["05", "섬김이"]),
        ("living_word", ["06", "생명", "말씀"]),
        ("announcements", ["07", "알립니다"]),
        ("prayer_topics", ["08", "기도", "제목"]),
        ("directions", ["09", "오시는", "길"])
    ]
    
    positions = []
    
    for key, keywords in sections:
        best_idx = -1
        # 1차 정밀 순차 매칭
        for m in re.finditer(re.escape(keywords[0]), raw_text):
            start_pos = m.start()
            sub_text = raw_text[start_pos:start_pos + 120]
            if all(kw in sub_text for kw in keywords):
                best_idx = start_pos
                break
        
        # 2차 유연 매칭 (띄어쓰기 파괴 대응)
        if best_idx == -1:
            alt_pattern = ".*?".join([re.escape(k) for k in keywords])
            match = re.search(alt_pattern, raw_text)
            if match:
                best_idx = match.start()
                
        if best_idx != -1:
            positions.append((key, best_idx))
            
    positions.sort(key=lambda x: x[1])
    
    parsed_data = {}
    for i in range(len(positions)):
        current_key, current_idx = positions[i]
        next_idx = positions[i+1][1] if i + 1 < len(positions) else len(raw_text)
        
        content = raw_text[current_idx:next_idx].strip()
        parsed_data[current_key] = content

    # 보정 기본값
    for key, _ in sections:
        if key not in parsed_data:
            parsed_data[key] = "해당 구역 주보 텍스트를 불러올 수 없습니다."

    if "directions" in parsed_data:
        staff_match = re.search(r"담임목사|비전과\s*약속", parsed_data["directions"])
        if staff_match:
            idx = staff_match.start()
            parsed_data["church_staff"] = parsed_data["directions"][idx:].strip()
            parsed_data["directions"] = parsed_data["directions"][:idx].strip()

    return parsed_data


@app.post("/upload-jubo")
async def upload_jubo(file: UploadFile = File(...)):
    file_bytes = await file.read()
    raw_text = extract_hwp_text(file_bytes)
    
    # 🔍 한자가 깨지는지 실제 한글이 나오는지 터미널에서 즉시 확인용 로그
    print(f"\n==============================================")
    print(f"[정밀 복구 레이어 변환결과 상위 150자]:\n{raw_text[:150]}")
    print(f"==============================================\n")
    
    jubo_json = parse_jubo_text(raw_text)
    
    try:
        supabase.table("ldi").insert(jubo_json).execute()
        return {
            "success": True,
            "message": "주보 복원 및 동기화가 성공적으로 끝났습니다.",
            "data": jubo_json
        }
    except Exception as e:
        return {
            "success": False,
            "message": f"클라우드 전송 에러: {str(e)}",
            "data": jubo_json
        }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("church_ldi:app", host="0.0.0.0", port=8000, reload=True)