from io import BytesIO

import pytest
from docx import Document
from pypdf import PdfWriter
from app.resume import read_resume


def test_inputs():
    assert read_resume(" C++ ") == "C++"
    doc = Document()
    doc.add_paragraph("C++")
    buf = BytesIO()
    doc.save(buf)
    assert read_resume("实习","a.docx",buf.getvalue()) == "C++\n实习"
    pdf = PdfWriter()
    pdf.add_blank_page(width=300,height=300)
    blank = BytesIO()
    pdf.write(blank)
    for name, data in [("a.pdf",blank.getvalue()),("a.pdf",b"bad"),("a.docx",b""),("",b"")]:
        with pytest.raises(ValueError):
            read_resume("",name,data)
