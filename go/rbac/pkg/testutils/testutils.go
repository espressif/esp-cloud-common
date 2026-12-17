// SPDX-FileCopyrightText: 2024-2026 Espressif Systems (Shanghai) CO LTD
//
// SPDX-License-Identifier: Apache-2.0

package testutils

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"

	"github.com/espressif/esp-cloud-common/go/rbac/constants"
	"github.com/espressif/esp-cloud-common/go/rbac/pkg/logger"
)

func ReadJsonFile(fileName string, out interface{}) error {
	content, err := os.ReadFile(GetTCFilePath(fileName))
	if err != nil {
		return fmt.Errorf("error when opening file: %w", err)
	}

	// Now let's un-marshall the data into `payload`
	err = json.Unmarshal(content, out)
	if err != nil {
		return fmt.Errorf("error during unmarshal: %w", err)
	}
	return nil
}

func GetTCFilePath(fileName string) string {
	wd, err := os.Getwd()
	if err != nil {
		logger.LogError("Error Reading file: ", err)
		return constants.EMPTY_STRING
	}
	return filepath.Join(wd, fileName)
}
