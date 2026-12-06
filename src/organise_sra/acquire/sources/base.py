"""数据源公共件: 回退链顺序与远程文件元组 (https 网址, md5, 字节数)."""
SOURCES = ["auto", "ena-fastq", "aws-http", "ena-sra", "sra-tools"]


SOURCE_CHAIN = ["ena-fastq", "aws-http", "ena-sra", "sra-tools"]      # --source auto 的回退顺序
