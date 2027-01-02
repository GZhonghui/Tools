// 通过 IMAP 拉取最近几天的邮件，每封连同附件原样保存为一个 .eml 文件；Go 1.18+，仅使用标准库。
//
// 用法（可从任意目录执行，参数均可省略）：
//
//	go run Mail/fetch_mail.go
//	go run Mail/fetch_mail.go --output-dir ~/Downloads/mails
//
//	--output-dir PATH   本次的保存目录，优先于配置中的 fetch_output_dir；相对路径以当前工作目录为准
//	--status            显示后台进程的状态并退出，不会登录，也不会拉取邮件
//	--version           显示版本号并退出
//	--help              显示参数说明并退出
//
// 也可以编译后运行。编译产物和 config.json 放在同一目录，就能在系统和架构相同的其他机器上使用：
//
//	go build -o Mail/fetch_mail Mail/fetch_mail.go
//	./Mail/fetch_mail
//
// 后台进程：第一次运行时登录，并留下一个后台进程保持连接；之后再运行就直接用这条连接拉取，不用重新登录。
//   - 不会重复创建：同一台机器上，同一个系统用户的同一个邮箱帐号最多只有一个，fetch_mail.py 也共用它。
//     启动它之前必须先锁住锁文件，它运行期间一直占着这把锁。所以同时运行多个程序时，只有一个能启动它，
//     其余的会等它登录好再共用。它退出或被强制结束后，锁由系统自动释放，不影响下次启动。
//   - 例外：修改 username 或服务器设置后，会按新设置另外启动一个，原来的到时间自动退出；它运行时如果
//     手动删除了 /tmp/fetch_mail-<用户 ID>/，下次运行也会另外启动一个，原来的会在 5 分钟内自动退出。
//   - 它只负责保持登录，不会主动收信。掉线后它会退出，不会自己重连；下次运行程序时再登录，每次运行最多登录一次。
//   - 超过 fetch_keep_minutes 分钟没有使用就自动退出。
//   - 查看状态：go run Mail/fetch_mail.go --status
//   - 提前结束：pkill -f '[f]etch_mail.*--background'
//
// 配置：读取可执行文件同目录的 config.json，没有时读取本源文件同目录的。与 send_mail 共用，模板见 config.example.json。
// username、password 和 imap_host 必填，其余省略时使用默认值；smtp_* 和 send_* 只用于发信，拉取时会忽略。
//
//	username、password  与发信相同；password 填应用专用密码或授权码
//	imap_host           收信服务器，例如 imap.gmail.com、imap.qq.com；发信服务器是另一台，填在 smtp_host 中
//	imap_security       ssl（默认）或 starttls
//	imap_port           默认 993；使用 starttls 时默认 143
//	fetch_mailbox       要拉取的文件夹，默认 INBOX；可以写中文，例如 其他文件夹/工作
//	fetch_days          拉取最近几天的邮件，默认 3，可以是小数；按服务器收到邮件的时间计算
//	fetch_output_dir    保存目录，默认 mails；相对路径以 config.json 所在目录为准，也可用绝对路径或以 ~/ 开头
//	fetch_overwrite     默认 false，只下载新邮件，跳过保存目录中已有的；设为 true 时全部重新下载并覆盖
//	fetch_keep_minutes  后台进程在最后一次使用后保持登录的分钟数，默认 60，最多 1440；设为 0 时不留后台进程，每次都登录
//
// 输出：文件名为 <时间戳>_uid-<编号>_<标题>.eml，例如 1798607520_uid-3_会议提醒.eml。
// 时间戳是服务器收到邮件的 Unix 时间（秒），可用 date -d @1798607520 换算成本地时间。
// 编号是邮件服务器分配的 UID，同一文件夹内不重复，用来区分时间和标题都相同的邮件。
// 同一封邮件的文件名固定不变，重复运行不会多出文件。
// 标题中不能用于文件名的字符换成 _，过长会截断，没有标题时写作 no-subject；邮件原文不受影响。
//
// 只读：不会把邮件标为已读，也不会移动或删除服务器上的邮件。后台进程只转发查询和下载邮件的命令，其他命令一律拒绝。
//
// 限制：
//   - 当前版本还没有用真实邮箱测试过，只在本地模拟服务器上测试过；fetch_mail.py 已用真实邮箱测试过。
//   - 只支持密码或授权码登录，不支持 OAuth2。Outlook.com 和 Microsoft 365 已停用 IMAP 密码登录，无法使用。
//   - QQ、网易等邮箱需要先在网页版设置中开启 IMAP 服务。
//   - 网易邮箱要求登录后先发送 ID 才能打开邮箱。程序已经处理，但只在模拟服务器上测试过，未用真实帐号验证。
//   - QQ 邮箱会限制短时间内多次登录，但没有公布具体次数。登录失败时程序直接退出，不会自动重试；
//     如果被限制，请等 10 到 15 分钟再运行。
//   - 只支持 Linux 和 macOS，目前只在 Linux 上测试过。
//   - 默认根据保存目录中的文件判断哪些邮件已经下载。文件被删除或移走后，只要邮件还在 fetch_days 天内，就会重新下载；
//     如果超过 fetch_days 天没有运行，中间收到的邮件会漏掉。
//   - 每次只拉取一个帐号的一个文件夹。
//   - Go 标准库不支持 GBK、ISO-2022-JP 等编码，标题使用这些编码时需要系统自带的 iconv。
//     没有 iconv 时，文件名中的标题会缺失或变成乱码，邮件内容不受影响。
//   - fetch_mail.py 的设置和文件名规则与本程序相同，可以换着用。只有极少数字符（例如 Big5 标题中的日文假名）
//     在两边的转码结果不同。fetch_overwrite 为 true 时换用另一个版本拉取，这样的邮件会多存一份。
//
// 退出码 0：全部成功，没有符合条件的邮件也算；1：配置、连接或登录出错，或有邮件拉取失败
// （单封失败不影响其余邮件）；2：命令行参数有误。用 go run 运行时，出错一律返回 1。
// 用 --status 查询时，不论有没有后台进程都返回 0。
// 修改本程序时，需要同步修改 fetch_mail.py。
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"
)

const (
	scriptVersion = "0.5.0"
	// 连续这么久没有收到数据就放弃；下载大附件的总时间不受限制。
	ioTimeout = 60 * time.Second
	// 后台进程空闲时每隔这么久和服务器联系一次，避免连接因空闲被断开。
	keepalive = 300 * time.Second
	// 确认连接是否有效时最多等待的时间，超过就当作已经掉线。
	checkTimeout = 5 * time.Second
	// 有其他脚本正在拉取时，最多等待的时间。
	busyTimeout = 600 * time.Second
	// 一条命令最多查询的邮件数，避免命令过长被服务器拒绝。
	batchSize = 100
	// 文件名最长 255 字节，扣除时间、UID 和扩展名后留给标题的长度。
	maxSubjectBytes = 200
)

// 邮件实际使用的字符常超出其声明的编码，统一按超集解码。
var charsetAliases = map[string]string{
	"ascii": "utf-8", "us-ascii": "utf-8", "utf8": "utf-8",
	"gb2312": "gb18030", "gbk": "gb18030", "big5": "cp950",
	"shift_jis": "cp932", "euc-kr": "cp949", "ks_c_5601-1987": "cp949",
}

// 后台进程只转发这几种命令，它们都不会改动邮箱。
var readOnlyCommand = regexp.MustCompile(`^\S+ (?:EXAMINE "(?:[^"\\\r\n]|\\["\\])*"|UID SEARCH SINCE [\w-]+` +
	`|UID FETCH [\d,]+ \(UID (?:INTERNALDATE|BODY\.PEEK\[\])\))\r\n$`)

var (
	literalSize  = regexp.MustCompile(`\{(\d+)\}$`)
	uidField     = regexp.MustCompile(`(?i)\bUID (\d+)`)
	dateField    = regexp.MustCompile(`(?i)\bINTERNALDATE "([^"]+)"`)
	headerEnd    = regexp.MustCompile(`\r?\n\r?\n`)
	subjectField = regexp.MustCompile(`(?im)^subject:(.*(?:\r?\n[ \t].*)*)`)
	lineBreak    = regexp.MustCompile(`\r?\n`)
	encodedWord  = regexp.MustCompile(`=\?([\w.:+-]+)(?:\*[^?\s]*)?\?([BbQq])\?(.*?)\?=`)
	notBase64    = regexp.MustCompile(`[^A-Za-z0-9+/]`)
	quotedByte   = regexp.MustCompile(`=[0-9A-Fa-f]{2}`)
	notPrintable = regexp.MustCompile(`[^\x20-\x7e]+`)
	unsafeChars  = regexp.MustCompile(`[\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\\/:*?"<>|]+`)
)

type config struct {
	Username     string   `json:"username"`
	Password     string   `json:"password"`
	IMAPHost     string   `json:"imap_host"`
	IMAPPort     *int     `json:"imap_port"`
	IMAPSecurity string   `json:"imap_security"`
	Mailbox      string   `json:"fetch_mailbox"`
	Days         *float64 `json:"fetch_days"`
	OutputDir    string   `json:"fetch_output_dir"`
	Overwrite    *bool    `json:"fetch_overwrite"`
	KeepMinutes  *float64 `json:"fetch_keep_minutes"`
}

// configDir 返回 config.json 所在目录：优先可执行文件的目录，其次源文件的目录。
// go run 生成的可执行文件在临时目录中，因此需要后者。
func configDir() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	dirs := []string{filepath.Dir(exe)}
	if _, source, _, ok := runtime.Caller(0); ok && filepath.IsAbs(source) {
		dirs = append(dirs, filepath.Dir(source))
	}
	for _, dir := range dirs {
		if _, err := os.Stat(filepath.Join(dir, "config.json")); err == nil {
			return dir, nil
		}
	}
	return "", fmt.Errorf("未找到 config.json，请复制 config.example.json 并填写（已查找 %s）", strings.Join(dirs, "、"))
}

func hasControl(s string) bool {
	return strings.IndexFunc(s, func(r rune) bool { return r < 32 || r == 127 }) >= 0
}

func isASCII(s string) bool {
	return strings.IndexFunc(s, func(r rune) bool { return r > unicode.MaxASCII }) < 0
}

// expandHome 把路径开头的 ~ 换成用户主目录。
func expandHome(path string) (string, error) {
	if path != "~" && !strings.HasPrefix(path, "~/") {
		return path, nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, path[1:]), nil
}

// loadConfig 读取并检查设置，返回时所有可选设置都已填好默认值。
// 可选设置省略、为 null 或为空字符串时都使用默认值。
func loadConfig() (config, error) {
	var cfg config
	dir, err := configDir()
	if err != nil {
		return cfg, err
	}
	path := filepath.Join(dir, "config.json")
	data, err := os.ReadFile(path)
	if err != nil {
		return cfg, err
	}
	if err := json.Unmarshal(data, &cfg); err != nil {
		return cfg, fmt.Errorf("%s 格式错误：%w", path, err)
	}
	for _, value := range []string{cfg.Username, cfg.Password, cfg.IMAPHost, cfg.Mailbox, cfg.OutputDir} {
		if hasControl(value) {
			return cfg, errors.New("config.json 中的字符串不能包含控制字符")
		}
	}
	if cfg.Username == "" || cfg.Password == "" || !isASCII(cfg.Username+cfg.Password) {
		return cfg, errors.New("请检查 config.json 中的 username 和 password，须为非空的 ASCII 字符串")
	}

	if cfg.IMAPHost == "" {
		return cfg, errors.New("请在 config.json 中填写 imap_host，格式见 config.example.json")
	}
	if cfg.IMAPSecurity == "" {
		cfg.IMAPSecurity = "ssl"
	}
	if cfg.IMAPSecurity != "ssl" && cfg.IMAPSecurity != "starttls" {
		return cfg, errors.New("config.json 中的 imap_security 须为 ssl 或 starttls")
	}
	if cfg.IMAPPort == nil {
		port := 993
		if cfg.IMAPSecurity == "starttls" {
			port = 143
		}
		cfg.IMAPPort = &port
	}
	if *cfg.IMAPPort < 1 || *cfg.IMAPPort > 65535 {
		return cfg, errors.New("config.json 中的 imap_port 须为 1 到 65535 之间的整数")
	}

	if cfg.Mailbox == "" {
		cfg.Mailbox = "INBOX"
	}
	if cfg.Days == nil {
		days := 3.0
		cfg.Days = &days
	}
	if *cfg.Days <= 0 || *cfg.Days > 36500 {
		return cfg, errors.New("config.json 中的 fetch_days 须为大于 0 且不超过 36500 的数字")
	}
	if cfg.Overwrite == nil {
		overwrite := false
		cfg.Overwrite = &overwrite
	}
	if cfg.KeepMinutes == nil {
		minutes := 60.0
		cfg.KeepMinutes = &minutes
	}
	if *cfg.KeepMinutes < 0 || *cfg.KeepMinutes > 1440 {
		return cfg, errors.New("config.json 中的 fetch_keep_minutes 须为 0 到 1440 之间的数字")
	}
	if cfg.OutputDir == "" {
		cfg.OutputDir = "mails"
	}
	if cfg.OutputDir, err = expandHome(cfg.OutputDir); err != nil {
		return cfg, err
	}
	// 相对路径以 config.json 所在目录为准，与运行命令时的工作目录无关。
	if !filepath.IsAbs(cfg.OutputDir) {
		cfg.OutputDir = filepath.Join(dir, cfg.OutputDir)
	}
	return cfg, nil
}

// timeoutConn 在每次读写前重新计时，只有对方长时间没有响应才会超时。
type timeoutConn struct {
	net.Conn
	timeout time.Duration
}

func (c *timeoutConn) Read(p []byte) (int, error) {
	c.SetReadDeadline(time.Now().Add(c.timeout))
	return c.Conn.Read(p)
}

func (c *timeoutConn) Write(p []byte) (int, error) {
	c.SetWriteDeadline(time.Now().Add(c.timeout))
	return c.Conn.Write(p)
}

// refusal 表示服务器拒绝了命令，或返回的内容不完整；此时连接仍然可用。
type refusal struct{ text string }

func (r refusal) Error() string { return r.text }

// response 是一条完整的服务器响应；以 {长度} 开头的数据块单独存放在 literals 中。
type response struct {
	text     string
	literals [][]byte
}

type imapClient struct {
	wire   *timeoutConn // 最底层的连接，用来调整超时时间。
	conn   net.Conn
	reader *bufio.Reader
	tag    int
}

func (c *imapClient) use(conn net.Conn) {
	c.conn, c.reader = conn, bufio.NewReader(conn)
}

func (c *imapClient) read() (response, error) {
	var resp response
	for {
		line, err := c.reader.ReadString('\n')
		if err != nil {
			return resp, fmt.Errorf("读取服务器响应失败：%w", err)
		}
		line = strings.TrimRight(line, "\r\n")
		resp.text += line
		size := literalSize.FindStringSubmatch(line)
		if size == nil {
			return resp, nil
		}
		n, err := strconv.ParseInt(size[1], 10, 64)
		if err != nil {
			return resp, err
		}
		var data bytes.Buffer
		if _, err := io.CopyN(&data, c.reader, n); err != nil {
			return resp, fmt.Errorf("读取服务器响应失败：%w", err)
		}
		resp.literals = append(resp.literals, data.Bytes())
	}
}

// run 执行一条命令并返回服务器在完成前发来的响应；服务器拒绝时返回 refusal。
func (c *imapClient) run(action, command string) ([]response, error) {
	c.tag++
	tag := fmt.Sprintf("A%d", c.tag)
	if _, err := io.WriteString(c.conn, tag+" "+command+"\r\n"); err != nil {
		return nil, err
	}
	var responses []response
	for {
		resp, err := c.read()
		if err != nil {
			return nil, err
		}
		fields := strings.SplitN(resp.text, " ", 3)
		detail := strings.ToValidUTF8(fields[len(fields)-1], "\uFFFD")
		if fields[0] == tag {
			if len(fields) > 1 && strings.EqualFold(fields[1], "OK") {
				return responses, nil
			}
			return nil, refusal{action + "失败：" + detail}
		}
		if len(fields) > 1 && fields[0] == "*" && strings.EqualFold(fields[1], "BYE") {
			return nil, errors.New("服务器断开了连接：" + detail)
		}
		responses = append(responses, resp)
	}
}

func quote(s string) string {
	return `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(s) + `"`
}

// encodeMailbox 把文件夹名转换为修改版 UTF-7，IMAP 用它表示非 ASCII 的名称（RFC 3501 第 5.1.3 节）。
func encodeMailbox(name string) string {
	return notPrintable.ReplaceAllStringFunc(strings.ReplaceAll(name, "&", "&-"), func(s string) string {
		var data []byte
		for _, unit := range utf16.Encode([]rune(s)) {
			data = append(data, byte(unit>>8), byte(unit))
		}
		return "&" + strings.ReplaceAll(base64.RawStdEncoding.EncodeToString(data), "/", ",") + "-"
	})
}

// login 连接服务器并登录。
func login(cfg config) (*imapClient, error) {
	tcp, err := net.DialTimeout("tcp", net.JoinHostPort(cfg.IMAPHost, strconv.Itoa(*cfg.IMAPPort)), ioTimeout)
	if err != nil {
		return nil, err
	}
	wire := &timeoutConn{tcp, ioTimeout}
	secure := tls.Client(wire, &tls.Config{ServerName: cfg.IMAPHost, MinVersion: tls.VersionTLS12})
	c := &imapClient{wire: wire}
	if cfg.IMAPSecurity == "ssl" {
		c.use(secure)
	} else {
		c.use(wire)
	}
	greeting, err := c.read()
	if err != nil {
		return nil, err
	}
	if !strings.HasPrefix(strings.ToUpper(greeting.text), "* OK") {
		return nil, fmt.Errorf("服务器拒绝连接：%s", strings.ToValidUTF8(greeting.text, "\uFFFD"))
	}
	if cfg.IMAPSecurity == "starttls" {
		if _, err := c.run("STARTTLS ", "STARTTLS"); err != nil {
			return nil, err
		}
		// 换用新的缓冲区，加密之前收到的内容全部作废。
		c.use(secure)
	}

	capabilities, err := c.run("查询服务器能力", "CAPABILITY")
	if err != nil {
		return nil, err
	}
	if _, err := c.run("登录", "LOGIN "+quote(cfg.Username)+" "+quote(cfg.Password)); err != nil {
		var refused refusal
		if errors.As(err, &refused) {
			err = refusal{refused.text + "（如果是登录太频繁，请等 10 到 15 分钟再试，不要连续重试）"}
		}
		return nil, err
	}
	for _, resp := range capabilities {
		if strings.Contains(strings.ToUpper(resp.text)+" ", " ID ") {
			// 网易邮箱登录后必须先发送 ID 才能打开邮箱；其他服务器如何答复都不影响后续操作。
			c.run("发送 ID ", `ID ("name" "fetch_mail" "version" "`+scriptVersion+`")`)
			break
		}
	}
	return c, nil
}

// backgroundPaths 返回后台进程的套接字和锁文件。
// 同一个帐号的路径固定，Python 和 Go 版本也相同，因此共用一个后台进程。
func backgroundPaths(cfg config) (socketPath, lockPath string, err error) {
	dir := fmt.Sprintf("/tmp/fetch_mail-%d", os.Getuid())
	if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", "", err
	}
	// /tmp 是公共目录，要确认这个目录属于自己，并且其他用户无法进入。
	info, err := os.Lstat(dir)
	if err != nil {
		return "", "", err
	}
	owner, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.IsDir() || int(owner.Uid) != os.Getuid() || info.Mode().Perm()&0o077 != 0 {
		return "", "", fmt.Errorf("%s 的所有者或权限不正确，请删除后重试", dir)
	}
	// 开头的 1 是前台与后台之间的协议版本，修改 readOnlyCommand 等约定时加一，避免用到旧的后台进程。
	account := strings.Join([]string{"1", cfg.IMAPHost, strconv.Itoa(*cfg.IMAPPort), cfg.IMAPSecurity, cfg.Username}, "\n")
	name := fmt.Sprintf("%x", sha256.Sum256([]byte(account)))[:16]
	return filepath.Join(dir, name+".sock"), filepath.Join(dir, name+".lock"), nil
}

// attach 经由后台进程使用它已登录的连接；它的问候语是 PREAUTH，表示不用再登录。
func attach(socketPath string) (*imapClient, error) {
	conn, err := net.Dial("unix", socketPath)
	if err != nil {
		return nil, err
	}
	// 后台进程一次只处理一个脚本，轮到时先确认连接有效，再发问候语。
	wire := &timeoutConn{conn, checkTimeout + time.Second}
	c := &imapClient{wire: wire}
	c.use(wire)
	if _, err := c.reader.Peek(1); errors.Is(err, os.ErrDeadlineExceeded) {
		fmt.Println("另一次拉取正在进行，等待它完成")
	}
	wire.timeout = busyTimeout
	greeting, err := c.read()
	if err == nil && !strings.HasPrefix(greeting.text, "* PREAUTH") {
		err = fmt.Errorf("后台进程的应答无效：%s", greeting.text)
	}
	if err != nil {
		conn.Close()
		return nil, err
	}
	wire.timeout = ioTimeout
	return c, nil
}

// tryLock 取得锁时返回锁文件，锁已被占用时返回 nil。
func tryLock(path string) (*os.File, error) {
	lock, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		lock.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, nil
		}
		return nil, err
	}
	return lock, nil
}

// startBackground 启动后台进程，等它登录完成。锁通过标准输入交给它，它退出时由系统自动释放。
func startBackground(lock *os.File) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	cmd := exec.Command(exe, "--background")
	cmd.Dir = "/"
	cmd.Stdin = lock
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	output, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	defer cmd.Process.Release()
	defer output.Close()
	result, _ := bufio.NewReader(output).ReadString('\n')
	switch result = strings.TrimSpace(result); result {
	case "OK":
		return nil
	case "":
		return errors.New("后台进程意外退出")
	default:
		return errors.New(result)
	}
}

// reuseOrLogin 在后台进程存在时使用它已登录的连接，不存在时登录一次并启动它。
func reuseOrLogin(cfg config) (*imapClient, error) {
	socketPath, lockPath, err := backgroundPaths(cfg)
	if err != nil {
		return nil, err
	}
	// 每 0.2 秒重试一次，最多约 2 分钟；等待其他脚本拉取的时间不计在内。
	for i := 0; i < 600; i++ {
		if c, err := attach(socketPath); err == nil {
			fmt.Println("使用后台已登录的连接")
			return c, nil
		}
		// 取得锁才能启动后台进程，所以不会重复。
		lock, err := tryLock(lockPath)
		if err != nil {
			return nil, err
		}
		if lock == nil {
			// 另一个脚本正在登录，或者后台进程正在退出。
			time.Sleep(200 * time.Millisecond)
			continue
		}
		err = startBackground(lock)
		lock.Close()
		if err != nil {
			return nil, err
		}
		fmt.Printf("已登录，后台进程会保持连接 %g 分钟\n", *cfg.KeepMinutes)
		// 这里失败也不再重试，保证一次运行最多登录一次。
		return attach(socketPath)
	}
	return nil, errors.New("后台进程一直没有响应，请结束它后重试：pkill -f '[f]etch_mail.*--background'")
}

// checkAlive 确认与服务器的连接仍然有效，同时避免它因空闲被断开；已经掉线时返回错误。
func (c *imapClient) checkAlive() error {
	c.wire.timeout = checkTimeout
	defer func() { c.wire.timeout = ioTimeout }()
	_, err := c.run("确认连接", "NOOP")
	return err
}

// lossyWriter 在前台断开后丢弃内容而不报错，让转发可以继续读完服务器的应答。
type lossyWriter struct {
	to  io.Writer
	err error
}

func (w *lossyWriter) Write(p []byte) (int, error) {
	if w.err == nil {
		_, w.err = w.to.Write(p)
	}
	return len(p), nil
}

// relay 把一条命令转发给服务器，再把完整的应答转发给前台，返回前台是否还在。
// 前台中途退出时仍然读完应答，这样连接还能继续使用，不用重新登录。
func (c *imapClient) relay(line, tag string, client net.Conn) (connected bool, err error) {
	if _, err := io.WriteString(c.conn, line); err != nil {
		return false, err
	}
	out := &lossyWriter{to: client}
	newResponse := true
	for {
		reply, err := c.reader.ReadString('\n')
		if err != nil {
			return false, err
		}
		io.WriteString(out, reply)
		size := literalSize.FindStringSubmatch(strings.TrimRight(reply, "\r\n"))
		if size == nil {
			if newResponse && strings.HasPrefix(reply, tag+" ") {
				return out.err == nil, nil
			}
			newResponse = true
			continue
		}
		n, err := strconv.ParseInt(size[1], 10, 64)
		if err != nil {
			return false, err
		}
		if _, err := io.CopyN(out, c.reader, n); err != nil {
			return false, err
		}
		// 数据块后面的内容仍属于同一条应答。
		newResponse = false
	}
}

// serveClient 处理一个前台脚本的命令，直到它退出。used 表示它是否使用了与服务器的连接，只查询状态不算；
// 只有与服务器的连接出错时才返回错误。
func (c *imapClient) serveClient(client net.Conn, status string) (used bool, err error) {
	io.WriteString(client, "* PREAUTH ready\r\n")
	lines := bufio.NewReader(client)
	for {
		line, err := lines.ReadString('\n')
		if err != nil {
			return used, nil
		}
		words := strings.SplitN(strings.TrimSpace(line), " ", 2)
		tag, command := words[0], words[len(words)-1]
		switch {
		case readOnlyCommand.MatchString(line):
			used = true
			if connected, err := c.relay(line, tag, client); err != nil || !connected {
				return used, err
			}
		case command == "XSTATUS":
			fmt.Fprintf(client, "* XSTATUS %s\r\n%s OK done\r\n", status, tag)
		case command == "CAPABILITY":
			fmt.Fprintf(client, "* CAPABILITY IMAP4rev1\r\n%s OK done\r\n", tag)
		case command == "LOGOUT":
			// 只结束前台的会话，与服务器的连接继续保留。
			fmt.Fprintf(client, "* BYE\r\n%s OK done\r\n", tag)
			return used, nil
		default:
			fmt.Fprintf(client, "%s BAD only read-only commands are allowed\r\n", tag)
		}
	}
}

// ownsLock 供后台进程确认锁文件仍是自己占着的那个；它被删除后，别的脚本可能已经另外启动了一个后台进程。
func ownsLock(lockPath string) bool {
	held, err := os.Stdin.Stat()
	if err != nil {
		return false
	}
	lock, err := os.Stat(lockPath)
	return err == nil && os.SameFile(held, lock)
}

// serve 是后台进程：登录一次后保持连接，供之后运行的脚本使用。
// 掉线、出错或超过保留时间没有使用时退出，不会自己重新登录。
func serve(cfg config) error {
	socketPath, lockPath, err := backgroundPaths(cfg)
	if err != nil {
		return err
	}
	if !ownsLock(lockPath) {
		return errors.New("后台进程由脚本自动启动，不需要手动运行")
	}
	// 更新锁文件的时间，避免系统定期清理 /tmp 时把它当作旧文件删除。
	if err := os.Chtimes(lockPath, time.Now(), time.Now()); err != nil {
		return err
	}
	c, err := login(cfg)
	if err != nil {
		return err
	}
	if err := os.Remove(socketPath); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: socketPath, Net: "unix"})
	if err != nil {
		return err
	}
	fmt.Println("OK")

	keep := time.Duration(*cfg.KeepMinutes * float64(time.Minute))
	started := time.Now()
	deadline := started.Add(keep)
	// 锁文件不再属于自己时直接退出，避免同时存在两个；这时套接字可能是新的后台进程的，不能删除。
	listener.SetUnlinkOnClose(false)
	for ownsLock(lockPath) {
		left := time.Until(deadline)
		if left <= 0 {
			os.Remove(socketPath)
			break
		}
		if left > keepalive {
			left = keepalive
		}
		listener.SetDeadline(time.Now().Add(left))
		conn, err := listener.Accept()
		if errors.Is(err, os.ErrDeadlineExceeded) {
			if err := c.checkAlive(); err != nil {
				return err
			}
			continue
		}
		if err != nil {
			return err
		}
		err = c.checkAlive()
		used := false
		if err == nil {
			remaining := time.Until(deadline)
			if remaining < 0 {
				remaining = 0
			}
			status := fmt.Sprintf("%d %d %d", os.Getpid(), int(time.Since(started).Seconds()), int(remaining.Seconds()))
			used, err = c.serveClient(&timeoutConn{conn, ioTimeout}, status)
		}
		conn.Close()
		if err != nil {
			return err
		}
		if used {
			deadline = time.Now().Add(keep)
		}
	}
	listener.Close()
	c.run("退出登录", "LOGOUT")
	return nil
}

// duration 把秒数写成便于阅读的时长。
func duration(seconds int) string {
	hours, minutes := seconds/3600, seconds%3600/60
	switch {
	case seconds < 60:
		return fmt.Sprintf("%d 秒", seconds)
	case hours == 0:
		return fmt.Sprintf("%d 分钟", minutes)
	case minutes == 0:
		return fmt.Sprintf("%d 小时", hours)
	}
	return fmt.Sprintf("%d 小时 %d 分钟", hours, minutes)
}

// showStatus 显示后台进程的状态。只是查询，不会登录，也不会推迟自动退出的时间。
func showStatus(cfg config) error {
	socketPath, lockPath, err := backgroundPaths(cfg)
	if err != nil {
		return err
	}
	server := fmt.Sprintf("%s:%d", cfg.IMAPHost, *cfg.IMAPPort)
	conn, err := net.Dial("unix", socketPath)
	if err != nil {
		if _, err := os.Stat(lockPath); err == nil {
			lock, err := tryLock(lockPath)
			if err != nil {
				return err
			}
			if lock == nil {
				fmt.Println(server, "后台进程正在登录或退出，请稍后再查")
				return nil
			}
			lock.Close()
		}
		fmt.Println(server, "没有后台进程，下次拉取时会重新登录")
		return nil
	}
	defer conn.Close()
	// 后台进程会先确认与服务器的连接有效再应答；等到超时，说明它正忙着处理别的脚本。
	conn.SetDeadline(time.Now().Add(checkTimeout + time.Second))
	reader := bufio.NewReader(conn)
	reply, err := reader.ReadString('\n')
	if err == nil {
		io.WriteString(conn, "1 XSTATUS\r\n")
		reply, err = reader.ReadString('\n')
	}
	if errors.Is(err, os.ErrDeadlineExceeded) {
		fmt.Println(server, "后台进程正在拉取邮件，与服务器的连接正在使用")
		return nil
	}
	if err != nil {
		fmt.Println(server, "后台进程已经掉线并退出，下次拉取时会重新登录")
		return nil
	}
	fmt.Println(server, "后台进程正在运行，与服务器的连接正常")
	// 0.3.0 启动的后台进程不认识 XSTATUS，这时只显示上面一行。
	var pid, uptime, left int
	if n, _ := fmt.Sscanf(reply, "* XSTATUS %d %d %d", &pid, &uptime, &left); n == 3 {
		fmt.Printf("进程号 %d，已登录 %s，%s内没有拉取邮件就自动退出\n", pid, duration(uptime), duration(left))
	}
	return nil
}

// connect 取得已登录的连接，并以只读方式打开邮箱。
func connect(cfg config) (*imapClient, error) {
	open := login
	if *cfg.KeepMinutes > 0 {
		open = reuseOrLogin
	}
	c, err := open(cfg)
	if err != nil {
		return nil, err
	}
	// EXAMINE 以只读方式打开，由服务器保证不改动邮箱。
	if _, err := c.run("打开邮箱 "+cfg.Mailbox+" ", "EXAMINE "+quote(encodeMailbox(cfg.Mailbox))); err != nil {
		return nil, err
	}
	return c, nil
}

// listMessages 返回按 UID 排序的邮件及其收到时间；没有有效时间的邮件不在 map 中。
func listMessages(c *imapClient, since time.Time) ([]int, map[int]time.Time, error) {
	// IMAP 只能按日期搜索，日期又以服务器时区为准，所以多查一天，再由调用方按时间精确筛选。
	firstDay := since.Add(-24 * time.Hour).Format("02-Jan-2006")
	responses, err := c.run("搜索邮件", "UID SEARCH SINCE "+firstDay)
	if err != nil {
		return nil, nil, err
	}
	seen := make(map[int]bool)
	var uids []int
	for _, resp := range responses {
		fields := strings.Fields(resp.text)
		if len(fields) < 2 || !strings.EqualFold(fields[1], "SEARCH") {
			continue
		}
		for _, field := range fields[2:] {
			uid, err := strconv.Atoi(field)
			if err != nil {
				return nil, nil, fmt.Errorf("无法识别的搜索结果：%s", field)
			}
			if !seen[uid] {
				seen[uid] = true
				uids = append(uids, uid)
			}
		}
	}
	sort.Ints(uids)

	times := make(map[int]time.Time)
	for start := 0; start < len(uids); start += batchSize {
		end := start + batchSize
		if end > len(uids) {
			end = len(uids)
		}
		var batch []string
		for _, uid := range uids[start:end] {
			batch = append(batch, strconv.Itoa(uid))
		}
		responses, err := c.run("读取收到时间", "UID FETCH "+strings.Join(batch, ",")+" (UID INTERNALDATE)")
		if err != nil {
			return nil, nil, err
		}
		for _, resp := range responses {
			// 服务器可能夹带其他邮件的状态更新，缺少这两项的行直接忽略。
			uid, date := uidField.FindStringSubmatch(resp.text), dateField.FindStringSubmatch(resp.text)
			if uid == nil || date == nil {
				continue
			}
			number, err := strconv.Atoi(uid[1])
			if err != nil {
				continue
			}
			if received, err := time.Parse("2-Jan-2006 15:04:05 -0700", strings.TrimSpace(date[1])); err == nil {
				times[number] = received
			}
		}
	}
	return uids, times, nil
}

func download(c *imapClient, uid int) ([]byte, error) {
	// BODY.PEEK 与 BODY 的区别是不会把邮件标为已读。
	responses, err := c.run("下载", fmt.Sprintf("UID FETCH %d (UID BODY.PEEK[])", uid))
	if err != nil {
		return nil, err
	}
	for _, resp := range responses {
		if len(resp.literals) > 0 {
			return resp.literals[0], nil
		}
	}
	return nil, refusal{"服务器没有返回邮件内容，邮件可能刚被删除"}
}

// decodeText 解码标题片段，丢弃无法解码的字节；未知编码按 UTF-8 处理。
func decodeText(data []byte, charset string) string {
	if alias, ok := charsetAliases[charset]; ok {
		charset = alias
	}
	if charset != "utf-8" {
		// Go 标准库没有 GB18030、ISO-2022-JP 等编码表，交给系统自带的 iconv。
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, "iconv", "-c", "-f", charset, "-t", "UTF-8")
		cmd.Stdin = bytes.NewReader(data)
		// 末尾字符不完整时 iconv 会以非零状态退出，但前面的内容已经转换好。
		if out, err := cmd.Output(); err == nil || len(out) > 0 {
			data = out
		}
	}
	return strings.ToValidUTF8(string(data), "")
}

// decodeWord 解码 RFC 2047 编码词的内容，容忍不规范的填充和字符。
func decodeWord(encoding string, data []byte) []byte {
	if strings.EqualFold(encoding, "B") {
		data = notBase64.ReplaceAll(data, nil)
		if len(data)%4 == 1 {
			data = data[:len(data)-1]
		}
		decoded, _ := base64.RawStdEncoding.DecodeString(string(data))
		return decoded
	}
	return quotedByte.ReplaceAllFunc(bytes.ReplaceAll(data, []byte("_"), []byte(" ")), func(s []byte) []byte {
		value, _ := strconv.ParseUint(string(s[1:]), 16, 8)
		return []byte{byte(value)}
	})
}

// messageSubject 取出邮件标题；只用于文件名，邮件原文不受影响。
func messageSubject(raw []byte) string {
	if end := headerEnd.FindIndex(raw); end != nil {
		raw = raw[:end[0]]
	}
	field := subjectField.FindSubmatch(raw)
	if field == nil {
		return ""
	}
	value := lineBreak.ReplaceAll(field[1], nil)
	type piece struct {
		charset string
		data    []byte
	}
	var pieces []piece
	position := 0
	for _, word := range encodedWord.FindAllSubmatchIndex(value, -1) {
		gap := value[position:word[0]]
		position = word[1]
		// 相邻编码词之间的空白不属于标题。
		if len(bytes.Trim(gap, " \t\r\n\v\f")) > 0 {
			pieces = append(pieces, piece{"utf-8", gap})
		}
		charset := strings.ToLower(string(value[word[2]:word[3]]))
		data := decodeWord(string(value[word[4]:word[5]]), value[word[6]:word[7]])
		if last := len(pieces) - 1; last >= 0 && pieces[last].charset == charset {
			// 有的发件程序会把一个汉字拆到两个编码词中，需要先拼接字节再解码。
			pieces[last].data = bytes.Join([][]byte{pieces[last].data, data}, nil)
		} else {
			pieces = append(pieces, piece{charset, data})
		}
	}
	pieces = append(pieces, piece{"utf-8", value[position:]})
	var subject strings.Builder
	for _, p := range pieces {
		subject.WriteString(decodeText(p.data, p.charset))
	}
	return subject.String()
}

// fileSubject 把标题转换为可以放进文件名的形式。
func fileSubject(raw []byte) string {
	subject := unsafeChars.ReplaceAllString(messageSubject(raw), "_")
	subject = strings.Join(strings.Fields(subject), " ")
	if len(subject) > maxSubjectBytes {
		n := maxSubjectBytes
		for !utf8.RuneStart(subject[n]) {
			n--
		}
		subject = subject[:n]
	}
	if subject = strings.Trim(subject, " ._"); subject == "" {
		return "no-subject"
	}
	return subject
}

// writeFile 先写临时文件再改名，中途出错时不会留下残缺文件，也不会损坏已有文件。
func writeFile(path string, data []byte) error {
	temp, err := os.CreateTemp(filepath.Dir(path), ".fetch_mail-")
	if err != nil {
		return err
	}
	_, err = temp.Write(data)
	if closeErr := temp.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(temp.Name(), path)
	}
	if err != nil {
		os.Remove(temp.Name())
	}
	return err
}

// existingNames 返回目录中已有的 .eml 文件名。
func existingNames(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	var names []string
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".eml") {
			names = append(names, entry.Name())
		}
	}
	return names, nil
}

func anyHasPrefix(names []string, prefix string) bool {
	for _, name := range names {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	return false
}

// fetch 拉取邮件并返回失败的封数。
func fetch(cfg config) (int, error) {
	since := time.Now().UTC().Add(-time.Duration(*cfg.Days * 24 * float64(time.Hour)))
	if err := os.MkdirAll(cfg.OutputDir, 0o700); err != nil {
		return 0, err
	}
	fmt.Printf("%s:%d %s，最近 %g 天\n", cfg.IMAPHost, *cfg.IMAPPort, cfg.Mailbox, *cfg.Days)
	c, err := connect(cfg)
	if err != nil {
		return 0, err
	}
	defer c.conn.Close()
	// 连接时可能要等另一个脚本拉取完，之后再查看已有的文件，才不会重复下载。
	var existing []string
	if !*cfg.Overwrite {
		if existing, err = existingNames(cfg.OutputDir); err != nil {
			return 0, err
		}
	}
	uids, times, err := listMessages(c, since)
	if err != nil {
		return 0, err
	}

	var created, replaced, skipped, failed int
	for _, uid := range uids {
		received, ok := times[uid]
		if !ok {
			fmt.Fprintf(os.Stderr, "UID %d：服务器没有返回有效的收到时间\n", uid)
			failed++
			continue
		}
		if received.Before(since) {
			continue
		}
		prefix := fmt.Sprintf("%d_uid-%d_", received.Unix(), uid)
		// 不覆盖时凭时间和 UID 就能认出已有的邮件，不必重复下载。
		if anyHasPrefix(existing, prefix) {
			skipped++
			continue
		}
		raw, err := download(c, uid)
		if err != nil {
			var refused refusal
			if !errors.As(err, &refused) {
				return 0, err
			}
			// 单封邮件出错时继续处理其余邮件。
			fmt.Fprintf(os.Stderr, "UID %d：%v\n", uid, err)
			failed++
			continue
		}
		path := filepath.Join(cfg.OutputDir, prefix+fileSubject(raw)+".eml")
		label := "已保存"
		if _, err := os.Stat(path); err == nil {
			label = "已覆盖"
			replaced++
		} else {
			created++
		}
		if err := writeFile(path, raw); err != nil {
			return 0, err
		}
		fmt.Printf("%s：%s\n", label, path)
	}
	c.run("退出登录", "LOGOUT") // 邮件都已保存，退出登录时出错不影响结果。
	fmt.Printf("完成：新增 %d 封，覆盖 %d 封，跳过 %d 封，失败 %d 封\n", created, replaced, skipped, failed)
	return failed, nil
}

// options 是命令行参数；没有指定保存目录时 outputDir 为空字符串。
type options struct {
	outputDir          string
	status, background bool
}

func parseArgs() options {
	var o options
	usage := "本次的保存目录 `PATH`，优先于 config.json 中的 fetch_output_dir；相对路径以当前工作目录为准"
	flag.Func("output-dir", usage, func(value string) error {
		if value == "" {
			return errors.New("不能为空")
		}
		path, err := expandHome(value)
		if err != nil {
			return err
		}
		o.outputDir, err = filepath.Abs(path)
		return err
	})
	flag.BoolVar(&o.status, "status", false, "显示后台进程的状态并退出，不会登录，也不会拉取邮件")
	flag.BoolVar(&o.background, "background", false, "内部使用：脚本启动后台进程时自动传入")
	showVersion := flag.Bool("version", false, "显示版本号并退出")
	flag.Parse()
	if flag.NArg() > 0 {
		fmt.Fprintf(os.Stderr, "无法识别的参数：%s\n", strings.Join(flag.Args(), " "))
		flag.Usage()
		os.Exit(2)
	}
	if *showVersion {
		fmt.Printf("fetch_mail.go v%s\n", scriptVersion)
		os.Exit(0)
	}
	return o
}

func main() {
	o := parseArgs()
	if o.background {
		cfg, err := loadConfig()
		if err == nil {
			err = serve(cfg)
		}
		if err != nil {
			// 登录时的错误交给前台显示；之后前台已经退出，写不出去也没有影响。
			fmt.Println(strings.Join(strings.Fields(err.Error()), " "))
			os.Exit(1)
		}
		return
	}
	if o.status {
		cfg, err := loadConfig()
		if err == nil {
			err = showStatus(cfg)
		}
		if err != nil {
			fmt.Fprintf(os.Stderr, "查询失败：%v\n", err)
			os.Exit(1)
		}
		return
	}
	fmt.Printf("fetch_mail.go v%s\n", scriptVersion)
	cfg, err := loadConfig()
	if err == nil {
		if o.outputDir != "" {
			cfg.OutputDir = o.outputDir
		}
		var failed int
		if failed, err = fetch(cfg); err == nil && failed > 0 {
			os.Exit(1)
		}
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "拉取失败：%v\n", err)
		os.Exit(1)
	}
}
