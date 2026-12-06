// SPDX-License-Identifier: GPL-3.0-only
package main

import (
	"crypto/md5"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/wieku/danser-go/app/beatmap"
	"github.com/wieku/danser-go/app/beatmap/difficulty"
	"github.com/wieku/danser-go/app/dance"
	"github.com/wieku/danser-go/app/settings"
	"github.com/wieku/danser-go/framework/env"
)

func run() error {
	if len(os.Args) != 5 {
		return fmt.Errorf("usage: sv2-engine MAP.osu MD5 MODS STABLE_VERSION < compressed-frames")
	}
	path, err := filepath.Abs(os.Args[1])
	if err != nil {
		return err
	}
	mods, err := strconv.ParseUint(os.Args[3], 10, 32)
	if err != nil {
		return err
	}
	version, err := strconv.ParseInt(os.Args[4], 10, 32)
	if err != nil {
		return err
	}
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	hash := md5.New()
	size, err := io.Copy(hash, io.LimitReader(f, 32<<20+1))
	if err != nil {
		return err
	}
	if size > 32<<20 || !strings.EqualFold(fmt.Sprintf("%x", hash.Sum(nil)), os.Args[2]) {
		return fmt.Errorf("map hash mismatch or map too large")
	}
	env.Init("sv2-offline")
	settings.General.OsuSongsDir = filepath.Dir(path)
	settings.RECORD = true
	log.SetOutput(io.Discard)
	m := beatmap.ParseBeatMapFile(f)
	if m == nil {
		return fmt.Errorf("cannot parse map")
	}
	compressed, err := io.ReadAll(io.LimitReader(os.Stdin, 16<<20+1))
	if err != nil {
		return err
	}
	if len(compressed) > 16<<20 {
		return fmt.Errorf("frame block too large")
	}
	out, err := dance.OfflineScore(m, compressed, difficulty.Modifier(mods), int32(version))
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(out)
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
