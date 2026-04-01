# api/constants.py

# Mapping: OpenWeather_ID -> GSO_Code
# Khớp từ citylist.json của bạn và VIETNAM_PROVINCES (GSO)
WEATHER_TO_GSO = {
    # === RED RIVER DELTA ===
    1581130: 1,   # Ha Noi
    1905856: 26,  # Vinh Phuc
    1591449: 27,  # Bac Ninh
    1568758: 22,  # Tinh Quang Ninh
    1581326: 30,  # Hai Duong
    1581298: 31,  # Haiphong
    1580142: 33,  # Hung Yen
    1566346: 34,  # Thai Binh
    1905637: 35,  # Ha Nam
    1573517: 36,  # Nam Dinh
    1571968: 37,  # Ninh Binh

    # === NORTHERN MIDLANDS AND MOUNTAIN AREAS ===
    1581349: 2,   # Ha Giang
    1586185: 4,   # Cao Bang
    1591538: 6,   # Bac Kan
    1563287: 8,   # Tuyen Quang
    1576303: 10,  # Lao Cai
    1560349: 15,  # Yen Bai
    1566319: 19,  # Thai Nguyen
    1576633: 20,  # Lang Son
    1591527: 24,  # Bac Giang
    1905577: 25,  # Phu Tho
    1583477: 11,  # Dien Bien Phu
    1570815: 12,  # Phong Tho (Lai Chau)
    1567681: 14,  # Son La
    1580830: 17,  # Hoa Binh

    # === NORTH CENTRAL AND CENTRAL COASTAL AREAS ===
    1566166: 38,  # Thanh Hoa
    1559969: 40,  # Nghe An
    1581047: 42,  # Ha Tinh
    1568839: 44,  # Quang Bình
    1568738: 45,  # Quang Tri
    1565033: 46,  # Thua Thien Hue
    1583992: 48,  # Turan (Da Nang)
    1905516: 49,  # Quang Nam
    1568770: 51,  # Quang Ngai
    1587871: 52,  # Binh Dinh
    1569805: 54,  # Phu Yen
    1579634: 56,  # Khanh Hoa
    1559971: 58,  # Ninh Thuan
    1581882: 60,  # Binh Thuan

    # === CENTRAL HIGHLANDS ===
    1578500: 62,  # Kon Tum
    1581088: 81,  # Gia Lai
    1584169: 66,  # Dak Lak
    1577882: 68,  # Lam Dong

    # === SOUTHEAST ===
    1905480: 70,  # Binh Phuoc
    1566559: 72,  # Tay Ninh
    1905475: 70,  # Binh Duong
    1582720: 75,  # Dong Nai
    1584534: 77,  # Ba Ria - Vung Tau
    1566083: 79,  # Thanh pho Ho Chi Minh

    # === MEKONG RIVER DELTA ===
    1575788: 80,  # Long An
    1564676: 82,  # Tien Giang
    1587976: 83,  # Ben Tre
    1563926: 84,  # Tra Vinh
    1562693: 86,  # Vinh Long
    1582562: 87,  # Dong Thap
    1594446: 89,  # An Giang
    1579008: 91,  # Kien Giang
    1586203: 92,  # Can Tho
    1567788: 94,  # Soc Trang
    1905675: 95,  #  Bac Lieu
    1586443: 96,  # Ca Mau
}