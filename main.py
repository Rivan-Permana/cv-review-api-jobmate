# -*- coding: utf-8 -*-
"""
Aplikasi Web Flask untuk Menganalisis CV menggunakan Google Gemini API.

Endpoint /review menerima satu unggahan file PDF dengan form field 'user_cv'.
Aplikasi ini menganalisis CV berdasarkan standard industri profesional yang objektif,
tanpa menggunakan contoh CV sebagai referensi untuk menghindari bias penilaian.

Aplikasi ini menggunakan kunci API dari Secret Manager Google Cloud.
"""
import os
import json
import sys
import fitz  # PyMuPDF
import google.generativeai as genai
from flask import Flask, request, jsonify
from flask_cors import CORS
from itertools import cycle

# OCR imports with fallback handling
try:
    import pytesseract
    from PIL import Image
    import io
    
    # Set Tesseract path for different deployment environments
    import platform
    
    # Check if custom Tesseract path is set via environment variable
    custom_tesseract_path = os.environ.get('TESSERACT_CMD')
    if custom_tesseract_path:
        pytesseract.pytesseract.tesseract_cmd = custom_tesseract_path
        print(f"[INFO] Tesseract path diatur dari environment variable: {custom_tesseract_path}")
    else:
        # Auto-detect based on platform
        system = platform.system()
        
        if system == "Windows":
            # Windows paths
            possible_paths = [
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                r"C:\Users\{}\AppData\Local\Tesseract-OCR\tesseract.exe".format(os.environ.get('USERNAME', '')),
            ]
        elif system == "Linux":
            # Linux/Docker paths (common in cloud deployments)
            possible_paths = [
                "/usr/bin/tesseract",
                "/usr/local/bin/tesseract",
                "/opt/tesseract/bin/tesseract",
                "/app/tesseract/tesseract",  # Custom Docker path
            ]
        elif system == "Darwin":  # macOS
            # macOS paths
            possible_paths = [
                "/usr/local/bin/tesseract",
                "/opt/homebrew/bin/tesseract",
                "/usr/bin/tesseract",
            ]
        else:
            # Fallback for other systems
            possible_paths = ["/usr/bin/tesseract", "/usr/local/bin/tesseract"]
        
        # Try to find Tesseract executable
        tesseract_found = False
        for path in possible_paths:
            if os.path.exists(path):
                pytesseract.pytesseract.tesseract_cmd = path
                print(f"[INFO] Tesseract path diatur ke: {path}")
                tesseract_found = True
                break
        
        if not tesseract_found:
            print(f"[WARN] Tesseract executable tidak ditemukan di lokasi standar untuk {system}. Menggunakan PATH sistem.")
            print("[INFO] Untuk deployment, set environment variable TESSERACT_CMD dengan path yang benar.")
    
    OCR_AVAILABLE = True
    print("[INFO] OCR libraries berhasil dimuat.")
except ImportError as e:
    OCR_AVAILABLE = False
    print(f"[WARN] OCR libraries tidak tersedia: {e}. Fallback OCR akan dinonaktifkan.")

# --- Konfigurasi Aplikasi Flask ---
app = Flask(__name__)
CORS(app)  # Enable CORS for all routes

# --- Konfigurasi Multi API Key dengan Round-Robin ---
# Di Cloud Run, kunci API akan diambil dari Secret Manager.
# Untuk pengujian lokal, Anda masih bisa menggunakan .env.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    print("[WARN] Pustaka python-dotenv tidak ditemukan. Mengandalkan variabel lingkungan sistem.")

# Mengambil kunci API dari variabel lingkungan.
api_keys_str = os.environ.get('GOOGLE_API_KEYS')
if not api_keys_str:
    print("KESALAHAN: Variabel lingkungan 'GOOGLE_API_KEYS' tidak diatur.")
    api_keys = []
else:
    api_keys = [key.strip() for key in api_keys_str.split(',') if key.strip()]

if not api_keys:
    print("[WARN] Tidak ada kunci API yang berhasil dimuat. Panggilan API akan gagal.")
    key_cycler = cycle([None]) # Mencegah error jika daftar kosong
else:
    key_cycler = cycle(api_keys)
    print(f"[INFO] Berhasil memuat {len(api_keys)} kunci API untuk digunakan secara round-robin.")

def get_cv_schema():
    """
    Mendefinisikan dan mengembalikan skema JSON untuk output ulasan CV.
    """
    return {
        "type": "OBJECT",
        "properties": {
            "overall_score": {"type": "NUMBER", "description": "Skor keseluruhan dari 0-100 berdasarkan gabungan semua faktor."},
            "scores": {
                "type": "OBJECT",
                "properties": {
                    "ats": {"type": "NUMBER", "description": "Skor keramahan ATS (Applicant Tracking System) dari 0-100."},
                    "format": {"type": "NUMBER", "description": "Skor format dan keterbacaan dari 0-100."},
                    "content": {"type": "NUMBER", "description": "Skor kualitas dan kelengkapan konten dari 0-100."},
                    "impact": {"type": "NUMBER", "description": "Skor dampak dan kuantifikasi pencapaian dari 0-100."}
                }
            },
            "issues": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING", "description": "Judul singkat dari masalah yang ditemukan."},
                        "description": {"type": "STRING", "description": "Deskripsi detail dari masalah tersebut."},
                        "impact": {"type": "STRING", "description": "Tingkat dampak masalah (Tinggi, Sedang, Rendah)."}
                    }
                }
            },
            "strengths": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING", "description": "Judul singkat dari kekuatan yang ditemukan."},
                        "description": {"type": "STRING", "description": "Deskripsi detail dari kekuatan tersebut."}
                    }
                }
            },
            "keywords": {
                "type": "OBJECT",
                "properties": {
                    "well_used": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Kata kunci yang sudah digunakan dengan baik."},
                    "missing": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Kata kunci relevan yang hilang."},
                    "suggestions": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Saran kata kunci tambahan."}
                }
            },
            "line_by_line": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "section": {"type": "STRING", "description": "Bagian dari CV yang dianalisis (e.g., Ringkasan, Pengalaman Kerja)."},
                        "whats_working": {"type": "STRING", "description": "Apa yang sudah baik dari bagian ini."},
                        "needs_improvement": {"type": "STRING", "description": "Apa yang perlu ditingkatkan dari bagian ini."}
                    }
                }
            },
            "action_plan": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "week": {"type": "NUMBER", "description": "Nomor minggu untuk rencana aksi."},
                        "focus": {"type": "STRING", "description": "Fokus utama untuk minggu tersebut."},
                        "steps": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Langkah-langkah konkret yang harus dilakukan."}
                    }
                }
            },
            "skills": {
                "type": "OBJECT",
                "properties": {
                    "hardSkills": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Daftar hard skills yang terdeteksi dari CV."},
                    "softSkills": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Daftar soft skills yang terdeteksi dari CV."}
                }
            }
        }
    }

def review_cv_from_text(cv_text: str) -> dict:
    """
    Menganalisis teks CV yang diberikan menggunakan Gemini API berdasarkan standard industri profesional.
    """
    current_key = next(key_cycler)
    if not current_key:
        raise ValueError("Tidak ada kunci API yang tersedia untuk digunakan.")

    print(f"[INFO] Menggunakan API Key yang berakhir dengan '...{current_key[-4:]}'")
    genai.configure(api_key=current_key)

    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        response_schema=get_cv_schema()
    )
    model = genai.GenerativeModel(
        "gemini-1.5-flash",
        generation_config=generation_config
    )

    prompt = f"""
      Anda adalah seorang perekrut profesional dan ahli peninjau CV dengan pengalaman luas di berbagai industri.
      Tugas Anda adalah memberikan ulasan yang komprehensif dan objektif pada CV pengguna berdasarkan standard industri profesional.

      KRITERIA PENILAIAN OBJEKTIF:
      
      1. ATS COMPATIBILITY (25%):
         - Format yang machine-readable dan parseable
         - Penggunaan standard section headers (Experience, Education, Skills, dll)
         - Keyword optimization yang relevan dengan industri
         - Struktur yang konsisten dan logical
         - Penggunaan bullet points yang efektif
      
      2. CONTENT QUALITY (30%):
         - Quantified achievements dengan angka dan metrics
         - Relevant experience yang sesuai dengan career progression
         - Skills yang specific dan measurable
         - Professional language dan action-oriented verbs
         - Clear value proposition dan unique selling points
      
      3. FORMAT & STRUCTURE (25%):
         - Clear visual hierarchy dan readability
         - Consistent formatting dan typography
         - Appropriate length (1-2 halaman untuk most cases)
         - Professional appearance dan clean design
         - Logical flow dan organization
      
      4. IMPACT & RESULTS (20%):
         - Measurable outcomes dan business impact
         - Strong action verbs dan achievement-focused language
         - Clear demonstration of career growth
         - Evidence of problem-solving dan leadership
         - Relevance to target roles dan industry

      INSTRUKSI PENILAIAN:
      - Berikan skor 0-100 untuk setiap kategori berdasarkan kriteria objektif di atas
      - Identifikasi specific issues dengan tingkat dampak (Tinggi/Sedang/Rendah)
      - Highlight strengths yang sudah baik dan perlu dipertahankan
      - Berikan keyword analysis yang actionable
      - Sediakan line-by-line feedback untuk improvement
      - Buat action plan yang specific dan achievable
      - Analisis dan ekstrak skills yang terdeteksi dari CV:
        * Hard Skills: kemampuan teknis, sertifikasi, tools, software, bahasa pemrograman, dll
        * Soft Skills: leadership, komunikasi, teamwork, problem solving, adaptability, dll
      - Gunakan Bahasa Indonesia dalam semua output
      - Fokus pada objective criteria, bukan subjective preferences

      --- CV PENGGUNA (UNTUK DIULAS) ---
      {cv_text}
      ---
    """
    
    print("Mengirim permintaan ke Gemini API...")
    response = model.generate_content(prompt)
    return json.loads(response.text)

def extract_text_from_pdf_ocr(pdf_source) -> str:
    """
    Mengekstrak teks dari PDF menggunakan OCR sebagai fallback method.
    """
    if not OCR_AVAILABLE:
        raise ValueError("OCR libraries tidak tersedia untuk memproses PDF gambar.")
    
    try:
        if isinstance(pdf_source, str): # Jika input adalah path file
            doc = fitz.open(pdf_source)
        else: # Jika input adalah stream file
            pdf_source.seek(0)
            pdf_data = pdf_source.read()
            doc = fitz.open(stream=pdf_data, filetype="pdf")
        
        extracted_text = ""
        
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            
            # Convert PDF page to image
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))  # 2x zoom for better OCR accuracy
            img_data = pix.tobytes("png")
            
            # Use PIL to open the image
            image = Image.open(io.BytesIO(img_data))
            
            # Perform OCR
            page_text = pytesseract.image_to_string(image, lang='eng+ind')  # English + Indonesian
            extracted_text += page_text + "\n"
        
        doc.close()
        
        if not extracted_text.strip():
            raise ValueError("OCR tidak berhasil mengekstrak teks dari PDF.")
        
        print(f"[INFO] OCR berhasil mengekstrak {len(extracted_text)} karakter dari PDF.")
        return extracted_text.strip()
        
    except Exception as e:
        print(f"[ERROR] OCR gagal: {str(e)}")
        raise ValueError(f"Gagal mengekstrak teks menggunakan OCR: {str(e)}")

def extract_text_from_pdf(pdf_source) -> str:
    """
    Membuka file PDF dari stream (unggahan) atau path (lokal) dan mengekstrak teks.
    Menggunakan hybrid approach: text extraction pertama, OCR sebagai fallback.
    """
    try:
        if isinstance(pdf_source, str): # Jika input adalah path file
            doc = fitz.open(pdf_source)
        else: # Jika input adalah stream file
            # Reset stream position to beginning
            pdf_source.seek(0)
            pdf_data = pdf_source.read()
            
            # Validate PDF header
            if not pdf_data.startswith(b'%PDF'):
                raise ValueError("File bukan format PDF yang valid")
            
            doc = fitz.open(stream=pdf_data, filetype="pdf")
        
        # PRIMARY METHOD: Try normal text extraction first
        text = ""
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            page_text = page.get_text()
            text += page_text
        
        doc.close()
        
        # Check if sufficient text was extracted (minimum 50 characters for meaningful content)
        if text.strip() and len(text.strip()) >= 50:
            print(f"[INFO] Text extraction berhasil: {len(text)} karakter diekstrak.")
            return text
        
        # FALLBACK METHOD: Use OCR if text extraction failed or insufficient
        print("[INFO] Text extraction tidak mencukupi, mencoba OCR fallback...")
        return extract_text_from_pdf_ocr(pdf_source)
        
    except Exception as e:
        # If primary method fails completely, try OCR as last resort
        if "OCR" not in str(e):  # Avoid infinite recursion if OCR also fails
            print(f"[WARN] Text extraction gagal: {str(e)}. Mencoba OCR fallback...")
            try:
                return extract_text_from_pdf_ocr(pdf_source)
            except Exception as ocr_error:
                print(f"[ERROR] Kedua method gagal. Text: {str(e)}, OCR: {str(ocr_error)}")
                raise ValueError(f"Gagal mengekstrak teks dari PDF. Text extraction: {str(e)}. OCR fallback: {str(ocr_error)}")
        else:
            print(f"[ERROR] Gagal mengekstrak PDF: {str(e)}")
            raise ValueError(f"Gagal mengekstrak teks dari PDF: {str(e)}")

@app.route("/review", methods=["POST"])
def review_endpoint():
    """Endpoint untuk menerima file PDF dan mengembalikan ulasan CV berdasarkan standard industri."""
    if 'user_cv' not in request.files:
        return jsonify({"error": "Permintaan harus menyertakan file dengan form field 'user_cv'."}), 400

    user_cv_file = request.files['user_cv']

    try:
        # Ekstrak teks dari CV yang diunggah pengguna
        user_cv_text = extract_text_from_pdf(user_cv_file)
        if not user_cv_text.strip():
            return jsonify({"error": "Gagal mengekstrak teks dari file CV yang diunggah."}), 400
        
        print(f"[INFO] CV berhasil diekstrak, panjang teks: {len(user_cv_text)} karakter")

        # Kirim untuk diulas berdasarkan standard industri
        review_result = review_cv_from_text(user_cv_text)
        print("[SUCCESS] Ulasan CV berhasil dibuat berdasarkan standard objektif.")
        return jsonify(review_result)

    except Exception as e:
        print(f"[ERROR] Terjadi kesalahan saat memproses permintaan: {e}", file=sys.stderr)
        return jsonify({"error": f"Terjadi kesalahan internal: {str(e)}"}), 500

@app.route("/")
def index():
    """Endpoint root untuk verifikasi bahwa layanan berjalan."""
    return "CV Review Service is running."

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
